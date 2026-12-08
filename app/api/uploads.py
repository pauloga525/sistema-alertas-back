"""Carga de PDF de notas (una o muchas hojas por archivo): previsualización -> confirmación."""

import asyncio
from collections import Counter
from datetime import UTC, datetime
from typing import Annotated

from bson import ObjectId
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from gridfs.errors import NoFile
from pydantic import BaseModel
from pymongo import DeleteOne, UpdateOne

from app.api.common import jsonable, oid
from app.core.audit import audit
from app.core.config import get_settings
from app.core.db import db, fs
from app.core.roles import OPERATORS, Role
from app.core.security import CurrentUser, require_roles
from app.core.text import normalize, subject_key
from app.domain.phase_engine import trimestre_de_aporte
from app.services.alerts_service import recompute
from app.services.matcher import Matcher
from app.services.pdf_parser import PdfFormatError, parse_pdf
from app.services.school_years import AnioAbiertoQ, AnioQ, exigir_abierto

router = APIRouter(prefix="/api/uploads", tags=["cargas"])
Operator = Annotated[CurrentUser, Depends(require_roles(*OPERATORS))]
Reader = Annotated[CurrentUser, Depends(require_roles(*Role))]
Admin = Annotated[CurrentUser, Depends(require_roles(Role.ADMIN))]
RECOMPUTE_CONCURRENCY = 16


async def get_or_create_subject(nombre: str) -> dict:
    key = subject_key(nombre)
    s = await db().subjects.find_one({"nombreNormalizado": key})
    if s:
        return s
    doc = {"nombre": nombre.strip(), "nombreNormalizado": key, "tipo": "ANUAL", "creadoEn": datetime.now(UTC)}
    res = await db().subjects.insert_one(doc)
    return {**doc, "_id": res.inserted_id}


def _resumen_texto(valores: list[str], plural: str) -> str:
    uniq = list(dict.fromkeys(v for v in valores if v))
    if len(uniq) == 1:
        return uniq[0]
    return f"{len(uniq)} {plural}"


@router.post("", status_code=201)
async def upload_pdf(user: Operator, anio: AnioAbiertoQ, archivo: UploadFile = File(...)):
    """Lee el PDF (una o muchas hojas: asignatura x profesor x paralelo) y devuelve la previsualización."""
    s = get_settings()
    data = await archivo.read()
    if len(data) > s.max_upload_mb * 1024 * 1024:
        raise HTTPException(413, f"El archivo supera {s.max_upload_mb} MB")
    if not data.startswith(b"%PDF"):
        raise HTTPException(400, "El archivo no es un PDF")
    try:
        parsed = await run_in_threadpool(parse_pdf, data)
    except PdfFormatError as e:
        raise HTTPException(422, str(e))

    students = await db().students.find(
        {"anioLectivo": anio}, {"nombreNormalizado": 1, "nombreCompleto": 1, "curso": 1, "alumnoId": 1}
    ).to_list(None)
    matcher = Matcher(students)

    # Asignaturas ya existentes y notas ya guardadas para ese aporte (para avisar "reemplaza")
    subj_by_key = {
        x["nombreNormalizado"]: x
        async for x in db().subjects.find({"nombreNormalizado": {"$in": [subject_key(h.asignatura) for h in parsed.validas]}})
    }
    aportes = {h.aporte for h in parsed.validas if h.aporte}
    existentes = set()
    if subj_by_key and aportes:
        async for g in db().grades.find(
            {"anioLectivo": anio, "aporte": {"$in": list(aportes)}, "subjectId": {"$in": [x["_id"] for x in subj_by_key.values()]}},
            {"studentId": 1, "subjectId": 1, "aporte": 1},
        ):
            existentes.add((g["studentId"], g["subjectId"], g["aporte"]))

    filas: list[dict] = []
    hojas: list[dict] = []
    vistos: dict[tuple, int] = {}  # (studentId, asignatura) -> hoja: detecta alumnos repetidos en una asignatura
    advertencias = list(parsed.advertencias)
    duplicados = 0
    for hi, h in enumerate(parsed.hojas):
        subject = subj_by_key.get(subject_key(h.asignatura))
        hoja = {
            "idx": hi,
            "profesor": h.profesor,
            "asignatura": h.asignatura,
            "aporte": h.aporte,
            "etapa": h.etapa,
            "curso": h.curso,
            "paginas": h.paginas,
            "omitida": h.omitida,
            "tipoAsignatura": subject.get("tipo") if subject else None,
            "grupos": sorted({r.grupo for r in h.filas if r.grupo}),
            "advertencias": h.advertencias,
            "filas": 0,
            "emparejados": 0,
            "insumosBajos": 0,
        }
        for r in h.filas:
            m = matcher.match(r.alumno, h.etapa, h.curso, r.grupo)
            st = m["student"]
            bajos = [x["n"] for x in r.insumos if x["valor"] < 7]
            if st:
                k = (st["_id"], subject_key(h.asignatura), h.aporte)  # el mismo alumno en aporte 1 y 2 no es repetido
                if k in vistos and vistos[k] != hi:
                    duplicados += 1
                    if duplicados <= 30:
                        advertencias.append(
                            f"{st['nombreCompleto']} aparece dos veces en {h.asignatura} (págs. {parsed.hojas[vistos[k]].paginas[0]} y {h.paginas[0]}); se guardará la última"
                        )
                vistos[k] = hi
            filas.append(
                {
                    "idx": len(filas),
                    "hoja": hi,
                    "alumnoPdf": r.alumno,
                    "grupo": r.grupo,
                    "nota": r.nota,
                    "insumos": r.insumos,
                    "rp": r.rp,
                    "bajos": bajos,
                    "studentId": st["_id"] if st else None,
                    "alumnoBd": st["nombreCompleto"] if st else None,
                    "cursoBd": st["curso"]["codigo"] if st else None,
                    "metodo": m["metodo"],
                    "score": m["score"],
                    "reemplaza": bool(st and subject and (st["_id"], subject["_id"], h.aporte) in existentes),
                }
            )
            f = filas[-1]
            f["atencion"] = not st or m["metodo"] != "exacto"  # "reemplaza" se informa en el resumen
            hoja["filas"] += 1
            hoja["emparejados"] += 1 if st else 0
            hoja["insumosBajos"] += len(bajos)
        hojas.append(hoja)
    if duplicados > 30:
        advertencias.append(f"… y {duplicados - 30} alumnos repetidos más en la misma asignatura")

    # ¿Falta el aporte anterior? (solo asignaturas ya conocidas; una asignatura nueva no tiene historial)
    pares_por_aporte: dict[int, set] = {}
    for f in filas:
        h = parsed.hojas[f["hoja"]]
        subject = subj_by_key.get(subject_key(h.asignatura))
        if f["studentId"] and subject and h.aporte and not h.omitida:
            pares_por_aporte.setdefault(h.aporte, set()).add((f["studentId"], subject["_id"]))
    por_id = {x["_id"]: x for x in subj_by_key.values()}
    faltantes: list[str] = []
    for ap, pares in sorted(pares_por_aporte.items()):
        faltantes += await aportes_faltantes(pares, anio, ap, por_id, pares_por_aporte.get(ap - 1))
    advertencias = faltantes + advertencias

    validas = [h for h in hojas if not h["omitida"]]
    # El PDF no se almacena: solo se guarda la información extraída (para no cargar la base con archivos).
    del data
    doc = {
        "archivo": archivo.filename,
        "paginas": parsed.paginas,
        "profesor": _resumen_texto([h["profesor"] for h in validas], "profesores"),
        "asignatura": _resumen_texto([h["asignatura"] for h in validas], "asignaturas"),
        "evaluacion": _resumen_texto([parsed.hojas[h["idx"]].evaluacion for h in validas], "evaluaciones"),
        "aporte": next(iter(aportes)) if len(aportes) == 1 else None,
        "etapa": _resumen_texto([h["etapa"] for h in validas], "etapas"),
        "curso": _resumen_texto([h["curso"] for h in validas], "cursos"),
        "anioLectivo": anio,
        "hojas": hojas,
        "advertencias": advertencias,
        "estado": "PREVIA",
        "subidoPor": user.email,
        "subidoEn": datetime.now(UTC),
        "aportesFaltantes": faltantes,
        "resumen": {
            "hojas": len(validas),
            "hojasOmitidas": len(hojas) - len(validas),
            "filas": len(filas),
            "emparejados": sum(1 for f in filas if f["studentId"]),
            "sinCoincidencia": sum(1 for f in filas if not f["studentId"]),
            "insumosBajos": sum(len(f["bajos"]) for f in filas),
            "reemplazan": sum(1 for f in filas if f["reemplaza"]),
            "otroParalelo": sum(1 for f in filas if f["studentId"] and f["metodo"] != "exacto"),
        },
    }
    res = await db().grade_uploads.insert_one(doc)
    # Las filas van en su propia colección: un PDF de todo el colegio supera el límite de 16 MB de un documento.
    for f in filas:
        f["uploadId"] = res.inserted_id
    for i in range(0, len(filas), 5000):
        await db().grade_upload_rows.insert_many(filas[i : i + 5000], ordered=False)
    await audit(user.email, "subir_pdf", "grade_uploads", res.inserted_id, {"archivo": archivo.filename, "hojas": len(validas)})
    return jsonable({**doc, "_id": res.inserted_id})


class ConfirmBody(BaseModel):
    aporte: int
    asignaciones: dict[str, str | None] = {}  # idx fila -> studentId (corrección manual) o null para excluir
    excluirHojas: list[int] = []  # hojas que no se guardan (p. ej. ASOCIACIONISMO si no aplica)


@router.post("/{upload_id}/confirm")
async def confirm_upload(upload_id: str, body: ConfirmBody, user: Operator):
    up = await db().grade_uploads.find_one({"_id": oid(upload_id)})
    if not up:
        raise HTTPException(404, "Carga no encontrada")
    if up["estado"] != "PREVIA":
        raise HTTPException(409, "Esta carga ya fue procesada")
    await exigir_abierto(up["anioLectivo"])
    if not 1 <= body.aporte <= 6:
        raise HTTPException(400, "Aporte debe estar entre 1 y 6")
    # compatibilidad con cargas previas de una sola hoja
    hojas = up.get("hojas") or [{"idx": 0, "asignatura": up["asignatura"], "profesor": up["profesor"], "omitida": None}]
    excluir = set(body.excluirHojas)
    anio = up["anioLectivo"]
    now = datetime.now(UTC)

    subjects: dict[int, dict] = {}
    aporte_hoja: dict[int, int] = {}  # cada hoja se guarda en SU aporte (un PDF puede traer aporte 1 y 2)
    avisos: list[str] = []
    for h in hojas:
        if h.get("omitida") or h["idx"] in excluir:
            continue
        if not h["asignatura"]:
            avisos.append(f"Hoja págs. {h.get('paginas')}: sin asignatura, no se guardó")
            continue
        ap = h.get("aporte") if h.get("aporte") and 1 <= h["aporte"] <= 6 else body.aporte
        subj = await get_or_create_subject(h["asignatura"])
        if subj.get("tipo") == "MEDIO_ANIO" and ap > 3:
            avisos.append(f"{subj['nombre']} es de medio año: el aporte {ap} no aplica, no se guardó")
            continue
        subjects[h["idx"]] = subj
        aporte_hoja[h["idx"]] = ap
    if not subjects:
        raise HTTPException(400, "No hay hojas para guardar")

    ops: list[UpdateOne] = []
    pares: set[tuple[ObjectId, ObjectId]] = set()
    nuevos: dict[tuple[ObjectId, ObjectId, int], dict] = {}
    omitidos = 0
    filas = up["filas"] if "filas" in up else db().grade_upload_rows.find({"uploadId": up["_id"]}).sort("idx", 1)
    async for f in _aiter(filas):
        subj = subjects.get(f.get("hoja", 0))
        if subj is None:
            continue
        sid = f["studentId"]
        key = str(f["idx"])
        if key in body.asignaciones:
            sid = oid(body.asignaciones[key]) if body.asignaciones[key] else None
        if sid is None:
            omitidos += 1
            continue
        hoja = hojas[f.get("hoja", 0)]
        ap = aporte_hoja[f.get("hoja", 0)]
        valores = {
            "insumos": f["insumos"],
            "nota": f["nota"],
            "rp": f["rp"],
            "profesor": hoja.get("profesor", ""),
            "grupo": f.get("grupo"),
            "trimestre": trimestre_de_aporte(ap, subj.get("tipo", "ANUAL")),
            "uploadId": up["_id"],
            "actualizadoEn": now,
        }
        ops.append(
            UpdateOne(
                {"studentId": sid, "subjectId": subj["_id"], "anioLectivo": anio, "aporte": ap},
                {"$set": valores, "$setOnInsert": {"creadoEn": now}},
                upsert=True,
            )
        )
        nuevos[(sid, subj["_id"], ap)] = valores
        pares.add((sid, subj["_id"]))
    # Historial: antes de reemplazar, se guarda la versión anterior de cada nota que cambia.
    cambiadas = await _guardar_versiones(nuevos, anio, up["_id"], user.email, now)
    for i in range(0, len(ops), 1000):
        await db().grades.bulk_write(ops[i : i + 1000], ordered=False)

    # Cada (alumno, asignatura) es independiente: se recalcula en paralelo con concurrencia acotada.
    con_alerta: set[ObjectId] = set()
    sem = asyncio.Semaphore(RECOMPUTE_CONCURRENCY)

    async def _one(sid: ObjectId, subj_id: ObjectId) -> None:
        async with sem:
            a = await recompute(sid, subj_id, anio)
        if a and a.get("fase", 0) > 0:
            con_alerta.add(sid)

    await asyncio.gather(*(_one(sid, subj_id) for sid, subj_id in pares))

    aportes_guardados = sorted({k[2] for k in nuevos})
    resultado = {
        "guardados": len(nuevos),
        "omitidos": omitidos,
        "alumnosConAlerta": len(con_alerta),
        "alumnos": len({sid for sid, _ in pares}),
        "asignaturas": len({s["_id"] for s in subjects.values()}),
        "reemplazadas": cambiadas["reemplazadas"],
        "cambiadas": cambiadas["cambiadas"],
        "avisos": avisos,
        "aportes": aportes_guardados,
    }
    por_id = {s["_id"]: s for s in subjects.values()}
    for ap in aportes_guardados:
        resultado["avisos"] += await aportes_faltantes({(k[0], k[1]) for k in nuevos if k[2] == ap}, anio, ap, por_id)
    await db().grade_uploads.update_one(
        {"_id": up["_id"]},
        {
            "$set": {
                "estado": "PROCESADA",
                "aporte": aportes_guardados[0] if len(aportes_guardados) == 1 else None,
                "aportes": aportes_guardados,
                "hojasExcluidas": sorted(excluir),
                "procesadoPor": user.email,
                "procesadoEn": now,
                "resultado": resultado,
            }
        },
    )
    # Las filas de previsualización ya no hacen falta: la información quedó en `grades`.
    await db().grade_upload_rows.delete_many({"uploadId": up["_id"]})
    await audit(user.email, "confirmar_carga", "grade_uploads", up["_id"], {"aportes": aportes_guardados, "hojas": len(subjects)})
    return resultado


GRADE_FIELDS = ("insumos", "nota", "rp", "profesor", "grupo")


async def _guardar_versiones(nuevos: dict, anio: str, upload_id, email: str, now) -> dict:
    """Copia a `grade_versions` las notas de este aporte que ya existían y se reemplazan con la nueva carga.

    Se guarda toda nota reemplazada (aunque no cambie) para poder restaurarla si el admin elimina la carga;
    el historial visible muestra solo las que cambiaron (`cambios` no vacío).
    """
    if not nuevos:
        return {"reemplazadas": 0, "cambiadas": 0}
    versiones: list[dict] = []
    reemplazadas = 0
    async for g in db().grades.find(
        {
            "anioLectivo": anio,
            "aporte": {"$in": list({k[2] for k in nuevos})},
            "subjectId": {"$in": list({k[1] for k in nuevos})},
            "studentId": {"$in": list({k[0] for k in nuevos})},
        }
    ):
        nuevo = nuevos.get((g["studentId"], g["subjectId"], g["aporte"]))
        if nuevo is None:
            continue
        reemplazadas += 1
        cambios = [k for k in ("insumos", "nota", "rp") if g.get(k) != nuevo.get(k)]
        versiones.append(
            {
                "gradeId": g["_id"],
                "studentId": g["studentId"],
                "subjectId": g["subjectId"],
                "anioLectivo": anio,
                "aporte": g["aporte"],
                "anterior": {k: g.get(k) for k in GRADE_FIELDS} | {"uploadId": g.get("uploadId"), "actualizadoEn": g.get("actualizadoEn")},
                "nuevo": {k: nuevo.get(k) for k in GRADE_FIELDS},
                "cambios": cambios,
                "reemplazadoPorUpload": upload_id,
                "reemplazadoPor": email,
                "reemplazadoEn": now,
            }
        )
    for i in range(0, len(versiones), 1000):
        await db().grade_versions.insert_many(versiones[i : i + 1000], ordered=False)
    return {"reemplazadas": reemplazadas, "cambiadas": sum(1 for v in versiones if v["cambios"])}


async def aportes_faltantes(pares: set[tuple], anio: str, aporte: int, subjects: dict, en_esta_carga: set[tuple] | None = None) -> list[str]:
    """Avisa por asignatura si el aporte anterior aún no se cargó para estos alumnos.

    `en_esta_carga`: pares (alumno, asignatura) del aporte anterior que vienen en el mismo PDF.
    """
    if aporte <= 1 or not pares:
        return []
    alumnos_por_asig: dict = {}
    for sid, subj_id in pares:
        alumnos_por_asig.setdefault(subj_id, set()).add(sid)
    con_previo: dict = {}
    async for g in db().grades.find(
        {
            "anioLectivo": anio,
            "aporte": aporte - 1,
            "subjectId": {"$in": list(alumnos_por_asig)},
            "studentId": {"$in": list({sid for sid, _ in pares})},
        },
        {"studentId": 1, "subjectId": 1},
    ):
        con_previo.setdefault(g["subjectId"], set()).add(g["studentId"])
    for sid, subj_id in en_esta_carga or ():
        con_previo.setdefault(subj_id, set()).add(sid)
    avisos = []
    for subj_id, alumnos in alumnos_por_asig.items():
        faltan = len(alumnos - con_previo.get(subj_id, set()))
        if faltan == 0:
            continue
        nombre = subjects.get(subj_id, {}).get("nombre", "Asignatura")
        if faltan == len(alumnos):
            avisos.append(f"{nombre}: aún no se ha cargado el aporte {aporte - 1}")
        else:
            avisos.append(f"{nombre}: {faltan} de {len(alumnos)} alumnos no tienen notas del aporte {aporte - 1}")
    return avisos


async def _aiter(src):
    """Itera igual una lista (cargas antiguas con filas embebidas) o un cursor async."""
    if isinstance(src, list):
        for x in src:
            yield x
    else:
        async for x in src:
            yield x


@router.get("/{upload_id}/filas")
async def upload_rows(
    upload_id: str,
    _: Reader,
    vista: str = "atencion",
    hoja: int | None = None,
    excluir: str = "",
    skip: int = 0,
    limit: int = 200,
):
    """Filas de la previsualización, paginadas. vista: atencion | bajos | sin | otro | todas. excluir: hojas '1,5,9'."""
    q: dict = {"uploadId": oid(upload_id)}
    if hoja is not None:
        q["hoja"] = hoja
    elif excluir:
        q["hoja"] = {"$nin": [int(x) for x in excluir.split(",") if x.strip().isdigit()]}
    if vista == "atencion":
        q["atencion"] = True
    elif vista == "bajos":
        q["bajos.0"] = {"$exists": True}
    elif vista == "sin":
        q["studentId"] = None
    elif vista == "otro":
        q["studentId"] = {"$ne": None}
        q["metodo"] = {"$ne": "exacto"}
    total = await db().grade_upload_rows.count_documents(q)
    items = await db().grade_upload_rows.find(q, {"uploadId": 0}).sort("idx", 1).skip(max(skip, 0)).limit(min(limit, 500)).to_list(None)
    return {"total": total, "items": jsonable(items)}


@router.get("/{upload_id}/sin-coincidencia")
async def unmatched_students(upload_id: str, _: Reader):
    """Alumnos del PDF que no se encontraron en la BD, agrupados por nombre (un alumno aparece en varias asignaturas)."""
    pipeline = [
        {"$match": {"uploadId": oid(upload_id), "studentId": None}},
        {"$sort": {"idx": 1}},
        {"$group": {"_id": "$alumnoPdf", "filas": {"$sum": 1}, "grupos": {"$addToSet": "$grupo"}, "hojas": {"$addToSet": "$hoja"}, "primeraFila": {"$first": "$idx"}}},
        {"$sort": {"_id": 1}},
        {"$limit": 500},
    ]
    up = await db().grade_uploads.find_one({"_id": oid(upload_id)}, {"hojas.curso": 1, "hojas.asignatura": 1})
    if not up:
        raise HTTPException(404, "Carga no encontrada")
    hojas = up.get("hojas", [])
    out = []
    async for g in await db().grade_upload_rows.aggregate(pipeline):
        cursos = sorted({str(hojas[h].get("curso", "")) for h in g["hojas"] if h < len(hojas)})
        out.append(
            {
                "alumnoPdf": g["_id"],
                "filas": g["filas"],
                "asignaturas": len({hojas[h].get("asignatura") for h in g["hojas"] if h < len(hojas)}),
                "curso": ", ".join(c for c in cursos if c),
                "grupos": sorted(x for x in g["grupos"] if x),
                "primeraFila": g["primeraFila"],
            }
        )
    return out


@router.get("")
async def list_uploads(_: Reader, anio: AnioQ, limit: int = 50):
    docs = await db().grade_uploads.find({"anioLectivo": anio}, {"filas": 0, "hojas": 0}).sort("subidoEn", -1).limit(min(limit, 200)).to_list(None)
    return jsonable(docs)


@router.get("/{upload_id}")
async def get_upload(upload_id: str, _: Reader):
    up = await db().grade_uploads.find_one({"_id": oid(upload_id)}, {"filas": 0})
    if not up:
        raise HTTPException(404, "Carga no encontrada")
    return jsonable(up)


@router.delete("/{upload_id}", status_code=204)
async def discard_upload(upload_id: str, user: Operator):
    """Descarta una previsualización (nada guardado aún): solo quien la subió o el admin."""
    up = await db().grade_uploads.find_one({"_id": oid(upload_id)})
    if not up:
        raise HTTPException(404, "Carga no encontrada")
    if up["estado"] != "PREVIA":
        raise HTTPException(409, "Las cargas ya guardadas solo las puede eliminar el administrador")
    if user.role != Role.ADMIN and up.get("subidoPor") != user.email:
        raise HTTPException(403, "Solo quien subió el PDF o el administrador pueden descartarlo")
    await _borrar_archivo(up)
    await audit(user.email, "descartar_carga", "grade_uploads", up["_id"])


@router.delete("/{upload_id}/guardada")
async def delete_processed_upload(upload_id: str, user: Admin):
    """Elimina un PDF ya guardado y deshace sus notas (solo ADMIN).

    - Nota que reemplazó a otra -> se restaura la versión anterior.
    - Nota nueva -> se elimina.
    - Si una carga posterior ya reemplazó notas de esta, hay que eliminar primero esa carga.
    Luego se recalculan las fases de los alumnos afectados.
    """
    up = await db().grade_uploads.find_one({"_id": oid(upload_id)})
    if not up:
        raise HTTPException(404, "Carga no encontrada")
    if up["estado"] == "ELIMINANDO":
        raise HTTPException(409, "Esta carga ya se está eliminando")
    await exigir_abierto(up["anioLectivo"])
    if up["estado"] == "PREVIA":
        await _borrar_archivo(up)
        await audit(user.email, "descartar_carga", "grade_uploads", up["_id"])
        return {"restauradas": 0, "eliminadas": 0, "recalculados": 0}

    posteriores = await db().grade_versions.distinct("reemplazadoPorUpload", {"anterior.uploadId": up["_id"]})
    posteriores = [p for p in posteriores if p != up["_id"]]
    if posteriores:
        otras = await db().grade_uploads.find({"_id": {"$in": posteriores}}, {"archivo": 1, "subidoEn": 1}).to_list(None)
        nombres = ", ".join(f"«{o.get('archivo')}»" for o in otras) or "una carga posterior"
        raise HTTPException(409, f"Notas de este PDF fueron reemplazadas después por {nombres}. Elimine primero esa carga.")

    # Se "reserva" la carga de forma atómica: un doble clic o una segunda pestaña no la procesan dos veces.
    tomada = await db().grade_uploads.find_one_and_update(
        {"_id": up["_id"], "estado": "PROCESADA"}, {"$set": {"estado": "ELIMINANDO", "eliminandoPor": user.email}}
    )
    if tomada is None:
        raise HTTPException(409, "Esta carga ya se está eliminando")

    restauradas = eliminadas = 0
    pares: set[tuple] = set()
    versiones = {v["gradeId"]: v["anterior"] async for v in db().grade_versions.find({"reemplazadoPorUpload": up["_id"]})}
    ops: list = []
    async for g in db().grades.find({"uploadId": up["_id"]}, {"studentId": 1, "subjectId": 1}):
        pares.add((g["studentId"], g["subjectId"]))
        anterior = versiones.get(g["_id"])
        if anterior:
            ops.append(UpdateOne({"_id": g["_id"]}, {"$set": anterior}))
            restauradas += 1
        else:
            ops.append(DeleteOne({"_id": g["_id"]}))
            eliminadas += 1
    for i in range(0, len(ops), 1000):
        await db().grades.bulk_write(ops[i : i + 1000], ordered=False)
    await db().grade_versions.delete_many({"reemplazadoPorUpload": up["_id"]})

    anio = up["anioLectivo"]
    sem = asyncio.Semaphore(RECOMPUTE_CONCURRENCY)

    async def _one(sid, subj_id):
        async with sem:
            await recompute(sid, subj_id, anio)

    await asyncio.gather(*(_one(sid, subj_id) for sid, subj_id in pares))
    await _borrar_archivo(up)
    res = {"restauradas": restauradas, "eliminadas": eliminadas, "recalculados": len(pares)}
    await audit(user.email, "eliminar_carga_guardada", "grade_uploads", up["_id"], {"archivo": up.get("archivo"), **res})
    return res


async def _borrar_archivo(up: dict) -> None:
    """Borra el registro de la carga y sus filas de previsualización (y el PDF si es una carga antigua que lo guardó)."""
    if up.get("fileId"):
        try:
            await fs().delete(up["fileId"])
        except NoFile:
            pass
    await db().grade_uploads.delete_one({"_id": up["_id"]})
    await db().grade_upload_rows.delete_many({"uploadId": up["_id"]})


class NuevoAlumno(BaseModel):
    fila: int  # idx de la fila sin coincidencia que origina el registro
    apellidos: str
    nombres: str
    cursoCodigo: str
    cedula: str = ""
    alumnoId: int | None = None  # código de Esemtia, si se conoce


@router.post("/{upload_id}/registrar-alumno", status_code=201)
async def register_student_from_upload(upload_id: str, body: NuevoAlumno, user: Operator):
    """Registra en la BD un alumno del PDF que no existe y lo vincula a todas sus filas sin coincidencia."""
    up = await db().grade_uploads.find_one({"_id": oid(upload_id)}, {"estado": 1, "anioLectivo": 1})
    if not up:
        raise HTTPException(404, "Carga no encontrada")
    if up["estado"] != "PREVIA":
        raise HTTPException(409, "Solo se pueden registrar alumnos en una carga sin guardar")
    await exigir_abierto(up["anioLectivo"])
    fila = await db().grade_upload_rows.find_one({"uploadId": up["_id"], "idx": body.fila})
    if not fila:
        raise HTTPException(404, "Fila no encontrada")
    if fila.get("studentId"):
        raise HTTPException(409, "Esa fila ya tiene un alumno asignado")
    apellidos, nombres = " ".join(body.apellidos.split()).upper(), " ".join(body.nombres.split()).upper()
    if not apellidos or not nombres:
        raise HTTPException(400, "Apellidos y nombres son obligatorios")
    anio = up["anioLectivo"]
    ref = await db().students.find_one({"anioLectivo": anio, "curso.codigo": body.cursoCodigo}, {"curso": 1})
    if not ref:
        raise HTTPException(400, f"El curso {body.cursoCodigo} no existe en {anio}")
    clave = normalize(f"{apellidos}, {nombres}")
    existe = await db().students.find_one({"anioLectivo": anio, "nombreNormalizado": clave}, {"nombreCompleto": 1, "curso.codigo": 1})
    if existe:
        raise HTTPException(409, f"Ya existe {existe['nombreCompleto']} ({existe['curso']['codigo']}): asígnelo con el buscador")
    if body.alumnoId is not None:
        if await db().students.find_one({"alumnoId": body.alumnoId, "anioLectivo": anio}, {"_id": 1}):
            raise HTTPException(409, f"El código de alumno {body.alumnoId} ya está en uso")
        alumno_id = body.alumnoId
    else:
        # Sin código de Esemtia: código provisional negativo; al reimportar el Excel se reemplaza por el real.
        menor = await db().students.find_one({"anioLectivo": anio, "alumnoId": {"$lt": 0}}, {"alumnoId": 1}, sort=[("alumnoId", 1)])
        alumno_id = (menor["alumnoId"] if menor else 0) - 1
    now = datetime.now(UTC)
    doc = {
        "alumnoId": alumno_id,
        "anioLectivo": anio,
        "cedula": body.cedula.strip(),
        "nombres": nombres,
        "apellidos": apellidos,
        "nombreCompleto": f"{apellidos}, {nombres}",
        "nombreNormalizado": clave,
        "tieneCaracteresDanados": False,
        "email": "",
        "curso": ref["curso"],
        "representantes": [],
        "registroManual": {"por": user.email, "en": now, "uploadId": up["_id"], "nombrePdf": fila["alumnoPdf"]},
        "creadoEn": now,
    }
    res = await db().students.insert_one(doc)
    sid = res.inserted_id

    # Vincula todas las filas sin coincidencia con el mismo nombre del PDF (una por asignatura).
    nombre_pdf = normalize(fila["alumnoPdf"])
    filas = [
        f
        async for f in db().grade_upload_rows.find({"uploadId": up["_id"], "studentId": None}, {"idx": 1, "hoja": 1, "alumnoPdf": 1})
        if normalize(f["alumnoPdf"]) == nombre_pdf
    ]
    await db().grade_upload_rows.update_many(
        {"_id": {"$in": [f["_id"] for f in filas]}},
        {"$set": {"studentId": sid, "alumnoBd": doc["nombreCompleto"], "cursoBd": ref["curso"]["codigo"], "metodo": "registrado", "score": 100, "atencion": False}},
    )
    inc: dict = {"resumen.emparejados": len(filas), "resumen.sinCoincidencia": -len(filas)}
    for h, n in Counter(f["hoja"] for f in filas).items():
        inc[f"hojas.{h}.emparejados"] = n
    await db().grade_uploads.update_one({"_id": up["_id"]}, {"$inc": inc})
    await audit(user.email, "registrar_alumno_desde_carga", "students", sid, {"alumno": doc["nombreCompleto"], "curso": ref["curso"]["codigo"], "filas": len(filas)})
    return jsonable({"alumno": {**doc, "_id": sid}, "filasVinculadas": len(filas)})
