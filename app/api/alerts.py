import re
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from gridfs.errors import NoFile
from pydantic import BaseModel

from app.api.common import jsonable, oid
from app.core.audit import audit
from app.core.config import get_settings
from app.core.db import db, fs
from app.core.roles import OPERATORS, Role
from app.core.security import CurrentUser, require_roles
from app.services.alerts_service import annotate, recompute, reopen_phase, update_item
from app.services.rules_service import get_params
from app.services.school_years import AnioQ, esta_cerrado, exigir_abierto

router = APIRouter(prefix="/api", tags=["alertas"])
Operator = Annotated[CurrentUser, Depends(require_roles(*OPERATORS))]
Reader = Annotated[CurrentUser, Depends(require_roles(*Role))]
Admin = Annotated[CurrentUser, Depends(require_roles(Role.ADMIN))]

ALLOWED_ATTACH = {"application/pdf", "image/png", "image/jpeg", "image/webp"}


def alert_filter(
    fase: int | None = None,
    curso: str | None = None,
    asignatura: str | None = None,
    estado: str | None = None,
    q: str | None = None,
    anio: str | None = None,
    cursos: list[str] | None = None,
) -> dict:
    # También se listan las asignaturas que quedaron sin fase porque se excluyeron insumos (para poder corregirlas).
    f: dict = {"anioLectivo": anio, "$or": [{"fase": {"$gt": 0}}, {"excluidos": {"$gt": 0}}]}
    if fase:
        f.pop("$or")
        f["fase"] = fase
    if cursos is not None:
        f["curso"] = {"$in": cursos}
    if curso:
        f["curso"] = curso
    if asignatura:
        f["asignatura"] = asignatura
    if estado:
        f["estado"] = estado
    if q:
        f["alumno"] = {"$regex": re.escape(q), "$options": "i"}
    return f


@router.get("/alerts")
async def list_alerts(
    _: Reader,
    anio: AnioQ,
    fase: int | None = None,
    curso: str | None = None,
    asignatura: str | None = None,
    estado: str | None = None,
    q: str | None = None,
    nivel: str | None = None,
    grado: str | None = None,
    soloVencidas: bool = False,
    page: int = 1,
    size: int = 50,
):
    params = await get_params(anio)
    f = alert_filter(fase, curso, asignatura, estado, q, anio=anio, cursos=await course_codes(nivel, grado, anio))
    size = max(1, min(size, 200))
    page = max(1, page)
    total = await db().alerts.count_documents(f)
    # Mismo orden que Alumnos: nivel → curso → paralelo; dentro, alumno y la fase más alta primero.
    orden = await ordered_course_codes(anio)
    pipeline: list[dict] = [
        {"$match": f},
        {"$project": {"triggers": 0}},
        {"$addFields": {"_cursoOrden": {"$indexOfArray": [orden, "$curso"]}}},
        {"$addFields": {"_cursoOrden": {"$cond": [{"$lt": ["$_cursoOrden", 0]}, len(orden), "$_cursoOrden"]}}},
        {"$sort": {"_cursoOrden": 1, "alumno": 1, "fase": -1, "asignatura": 1}},
    ]
    if not soloVencidas:
        pipeline += [{"$skip": (page - 1) * size}, {"$limit": size}]
    docs = await (await db().alerts.aggregate(pipeline)).to_list(None)
    items = [annotate(a, params) for a in docs]
    for a in items:
        a.pop("_cursoOrden", None)
    if soloVencidas:
        items = [a for a in items if a["fasesVencidas"] or a["inobservancia"]]
        total = len(items)
        items = items[(page - 1) * size : page * size]
    # resumen liviano de fases para la lista
    for a in items:
        a["resumenFases"] = {
            k: {"completa": v["completa"], "vigente": v.get("vigente", True)} for k, v in a.get("fases", {}).items()
        }
        a.pop("fases", None)
    return {"total": total, "page": page, "size": size, "items": jsonable(items)}


@router.get("/alerts/{alert_id}")
async def get_alert(alert_id: str, _: Reader):
    a = await db().alerts.find_one({"_id": oid(alert_id)})
    if not a:
        raise HTTPException(404, "Alerta no encontrada")
    lows = await db().low_insumos.find(
        {"studentId": a["studentId"], "subjectId": a["subjectId"], "anioLectivo": a["anioLectivo"]}
    ).sort([("aporte", 1), ("insumo", 1)]).to_list(None)
    grades = await db().grades.find(
        {"studentId": a["studentId"], "subjectId": a["subjectId"], "anioLectivo": a["anioLectivo"]}
    ).sort("aporte", 1).to_list(None)
    return jsonable({**annotate(a, await get_params(a["anioLectivo"])), "insumosBajos": lows, "notas": grades})


@router.post("/alerts/{alert_id}/fases/{fase}/items/{key}")
async def confirm_item(
    alert_id: str,
    fase: str,
    key: str,
    user: Operator,
    estado: str = Form(...),
    observacion: str = Form(""),
    fechaEjecucion: str | None = Form(None),
    archivo: UploadFile | None = File(None),
):
    al = await db().alerts.find_one({"_id": oid(alert_id)}, {"anioLectivo": 1})
    if not al:
        raise HTTPException(404, "Alerta no encontrada")
    await exigir_abierto(al["anioLectivo"])
    adjunto = None
    if archivo is not None and archivo.filename:
        if archivo.content_type not in ALLOWED_ATTACH:
            raise HTTPException(400, "Adjunto debe ser PDF o imagen (png, jpg, webp)")
        data = await archivo.read()
        if len(data) > get_settings().max_upload_mb * 1024 * 1024:
            raise HTTPException(413, "Adjunto demasiado grande")
        fid = await fs().upload_from_stream(
            archivo.filename, data, metadata={"contentType": archivo.content_type, "subidoPor": user.email, "alerta": alert_id}
        )
        adjunto = {"fileId": str(fid), "nombre": archivo.filename, "tipo": archivo.content_type}
    try:
        a = await update_item(
            oid(alert_id),
            fase,
            key,
            {"estado": estado, "observacion": observacion, "fechaEjecucion": fechaEjecucion, "adjunto": adjunto},
            user.email,
        )
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    await audit(user.email, "confirmar_item_fase", "alerts", alert_id, {"fase": fase, "item": key, "estado": estado, "adjunto": bool(adjunto)})
    return jsonable(annotate(a, await get_params(a["anioLectivo"])))


class ReabrirIn(BaseModel):
    motivo: str
    items: list[str] | None = None  # vacío = todas las acciones ya confirmadas de la fase


@router.post("/alerts/{alert_id}/fases/{fase}/reabrir")
async def reopen_phase_ep(alert_id: str, fase: str, body: ReabrirIn, user: Operator):
    """Vuelve a analizar una fase cuando se confirmó por error (p. ej. el docente reportó como cumplido algo que no fue)."""
    motivo = body.motivo.strip()
    if len(motivo) < 5:
        raise HTTPException(400, "Indique el motivo (mínimo 5 caracteres)")
    al = await db().alerts.find_one({"_id": oid(alert_id)}, {"anioLectivo": 1})
    if not al:
        raise HTTPException(404, "Alerta no encontrada")
    await exigir_abierto(al["anioLectivo"])
    try:
        a, reabiertos = await reopen_phase(oid(alert_id), fase, motivo[:500], body.items, user.email)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    await audit(user.email, "reabrir_fase", "alerts", alert_id, {"fase": fase, "items": reabiertos, "motivo": motivo[:500]})
    return jsonable(annotate(a, await get_params(a["anioLectivo"])))


@router.get("/files/{file_id}")
async def download_file(file_id: str, _: Reader):
    try:
        stream = await fs().open_download_stream(oid(file_id))
    except NoFile:
        raise HTTPException(404, "Archivo no encontrado")
    data = await stream.read()
    ctype = (stream.metadata or {}).get("contentType", "application/octet-stream")
    return StreamingResponse(
        iter([data]), media_type=ctype, headers={"Content-Disposition": f'inline; filename="{stream.filename}"'}
    )


# ---------- Alumnos y asignaturas ----------


# Niveles: EGB se divide por subnivel; Bachillerato es un solo nivel (la especialidad va en el paralelo).
NIVELES = {
    "PREP": {"curso.etapa": {"$regex": "^EDUCACI"}, "curso.subnivel": {"$regex": "Preparatoria", "$options": "i"}},
    "ELEM": {"curso.etapa": {"$regex": "^EDUCACI"}, "curso.subnivel": {"$regex": "Elemental", "$options": "i"}},
    "MEDIA": {"curso.etapa": {"$regex": "^EDUCACI"}, "curso.subnivel": {"$regex": "Media", "$options": "i"}},
    "SUP": {"curso.etapa": {"$regex": "^EDUCACI"}, "curso.subnivel": {"$regex": "Superior", "$options": "i"}},
    "BACH": {"curso.etapa": {"$regex": "^BACH"}},
}
# Orden: EGB antes que Bachillerato, luego grado numérico, especialidad y paralelo.
COURSE_SORT_FIELDS = {
    "_etapaOrden": {"$cond": [{"$regexMatch": {"input": {"$ifNull": ["$curso.etapa", ""]}, "regex": "^BACH"}}, 1, 0]},
    "_gradoNum": {"$convert": {"input": "$curso.grado", "to": "int", "onError": 99, "onNull": 99}},
}


@router.get("/students")
async def list_students(
    _: Reader,
    anio: AnioQ,
    q: str | None = None,
    estado: str | None = None,
    nivel: str | None = None,
    grado: str | None = None,
    curso: str | None = None,
    page: int = 1,
    size: int = 50,
):
    f: dict = {"anioLectivo": anio}
    if estado == "RETIRADO":
        f["estado"] = "RETIRADO"
    elif estado == "ACTIVO":
        f["estado"] = {"$ne": "RETIRADO"}
    if nivel in NIVELES:
        f.update(NIVELES[nivel])
    if grado:
        f["curso.grado"] = grado
    if curso:
        f["curso.codigo"] = curso
    if q:
        rq = re.escape(q)
        f["$or"] = [{"nombreCompleto": {"$regex": rq, "$options": "i"}}, {"cedula": {"$regex": rq}}]
    size = max(1, min(size, 200))
    page = max(1, page)
    total = await db().students.count_documents(f)
    pipeline = [
        {"$match": f},
        {"$project": {"representantes": 0}},
        {"$addFields": COURSE_SORT_FIELDS},
        {"$sort": {"_etapaOrden": 1, "_gradoNum": 1, "curso.subnivel": 1, "curso.paralelo": 1, "nombreNormalizado": 1}},
        {"$skip": (page - 1) * size},
        {"$limit": size},
        {"$project": {"_etapaOrden": 0, "_gradoNum": 0}},
    ]
    docs = await (await db().students.aggregate(pipeline)).to_list(None)
    retirados = await db().students.count_documents({**f, "estado": "RETIRADO"}) if estado != "ACTIVO" else 0
    return {"total": total, "retirados": retirados, "items": jsonable(docs)}


async def _courses(anio: str, match: dict | None = None) -> list[dict]:
    """Cursos (paralelos) del año en orden nivel → grado → especialidad → paralelo."""
    pipeline = [
        {"$match": {"anioLectivo": anio, **(match or {})}},
        {
            "$group": {
                "_id": "$curso.codigo",
                "nombre": {"$first": "$curso.nombre"},
                "etapa": {"$first": "$curso.etapa"},
                "subnivel": {"$first": "$curso.subnivel"},
                "grado": {"$first": "$curso.grado"},
                "paralelo": {"$first": "$curso.paralelo"},
                "alumnos": {"$sum": 1},
            }
        },
        {"$addFields": {"curso": {"etapa": "$etapa", "grado": "$grado"}}},
        {"$addFields": COURSE_SORT_FIELDS},
        {"$sort": {"_etapaOrden": 1, "_gradoNum": 1, "subnivel": 1, "paralelo": 1}},
    ]
    keys = ("nombre", "etapa", "subnivel", "grado", "paralelo", "alumnos")
    return [{"codigo": d["_id"], **{k: d.get(k) for k in keys}} async for d in await db().students.aggregate(pipeline)]


async def ordered_course_codes(anio: str) -> list[str]:
    return [c["codigo"] for c in await _courses(anio)]


async def course_codes(nivel: str | None, grado: str | None, anio: str) -> list[str] | None:
    """Códigos de curso de un nivel/grado; None si no se filtra por nivel ni grado."""
    if nivel not in NIVELES and not grado:
        return None
    match: dict = dict(NIVELES.get(nivel or "", {}))
    if grado:
        match["curso.grado"] = grado
    return [c["codigo"] for c in await _courses(anio, match)]


@router.get("/students/cursos")
async def list_courses(_: Reader, anio: AnioQ):
    return await _courses(anio)


@router.get("/students/{student_id}")
async def get_student(student_id: str, _: Reader):
    s = await db().students.find_one({"_id": oid(student_id)})
    if not s:
        raise HTTPException(404, "Alumno no encontrado")
    params = await get_params(s["anioLectivo"])
    alerts = [annotate(a, params) for a in await db().alerts.find({"studentId": s["_id"]}).to_list(None)]
    grades = await db().grades.find({"studentId": s["_id"]}).sort([("subjectId", 1), ("aporte", 1)]).to_list(None)
    subjects = {x["_id"]: x["nombre"] for x in await db().subjects.find().to_list(None)}
    for g in grades:
        g["asignatura"] = subjects.get(g["subjectId"], "")
    return jsonable({**s, "alertas": alerts, "notas": grades})


@router.get("/subjects")
async def list_subjects(_: Reader):
    return jsonable(await db().subjects.find().sort("nombre").to_list(None))


@router.patch("/subjects/{subject_id}")
async def set_subject_type(subject_id: str, body: dict, admin: Admin):
    tipo = body.get("tipo")
    if tipo not in ("ANUAL", "MEDIO_ANIO"):
        raise HTTPException(400, "tipo debe ser ANUAL o MEDIO_ANIO")
    sid = oid(subject_id)
    res = await db().subjects.update_one({"_id": sid}, {"$set": {"tipo": tipo}})
    if not res.matched_count:
        raise HTTPException(404, "Asignatura no encontrada")
    pairs = await db().grades.distinct("studentId", {"subjectId": sid})
    for st in pairs:
        for anio in await db().grades.distinct("anioLectivo", {"subjectId": sid, "studentId": st}):
            if not await esta_cerrado(anio):  # los años cerrados conservan sus fases tal como quedaron
                await recompute(st, sid, anio)
    await audit(admin.email, "tipo_asignatura", "subjects", subject_id, {"tipo": tipo})
    return {"ok": True, "recalculados": len(pairs)}


class EstadoAlumno(BaseModel):
    estado: str  # ACTIVO | RETIRADO
    motivo: str = ""
    fecha: str | None = None  # fecha de retiro (AAAA-MM-DD), por defecto hoy


@router.patch("/students/{student_id}/estado")
async def set_student_status(student_id: str, body: EstadoAlumno, admin: Admin):
    """Marca un alumno como retirado (o lo reactiva). Nunca se borra: sus notas, alertas y tareas se conservan."""
    if body.estado not in ("ACTIVO", "RETIRADO"):
        raise HTTPException(400, "estado debe ser ACTIVO o RETIRADO")
    s = await db().students.find_one({"_id": oid(student_id)}, {"anioLectivo": 1})
    if not s:
        raise HTTPException(404, "Alumno no encontrado")
    await exigir_abierto(s["anioLectivo"])
    if body.estado == "RETIRADO":
        upd = {
            "$set": {
                "estado": "RETIRADO",
                "retiro": {"fecha": body.fecha or datetime.now(UTC).date().isoformat(), "motivo": body.motivo.strip(), "por": admin.email, "origen": "manual"},
            }
        }
    else:
        upd = {"$set": {"estado": "ACTIVO"}, "$unset": {"retiro": ""}}
    await db().students.update_one({"_id": s["_id"]}, upd)
    await audit(admin.email, "estado_alumno", "students", student_id, body.model_dump())
    return jsonable(await db().students.find_one({"_id": s["_id"]}, {"representantes": 0}))
