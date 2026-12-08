"""Comparaciones: evolución de un alumno (aporte → trimestre → año) y comparativo de un curso/paralelo."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from app.api.alerts import course_codes
from app.api.common import jsonable, oid
from app.core.db import db
from app.core.roles import Role
from app.core.security import CurrentUser, require_roles
from app.domain.comparisons import delta, evolucion_asignatura, resumen_anio, tendencia
from app.services.rules_service import get_params
from app.services.school_years import AnioQ

router = APIRouter(prefix="/api", tags=["comparaciones"])
Reader = Annotated[CurrentUser, Depends(require_roles(*Role))]


async def _evolucion(student: dict, umbral: float) -> list[dict]:
    """Evolución de todas las asignaturas de un alumno en SU año lectivo."""
    sid, anio = student["_id"], student["anioLectivo"]
    grades = await db().grades.find({"studentId": sid, "anioLectivo": anio}).to_list(None)
    if not grades:
        return []
    por_asig: dict = {}
    for g in grades:
        por_asig.setdefault(g["subjectId"], []).append(g)
    subjects = {s["_id"]: s async for s in db().subjects.find({"_id": {"$in": list(por_asig)}})}
    triggers = {
        a["subjectId"]: a.get("triggers", [])
        async for a in db().alerts.find({"studentId": sid, "anioLectivo": anio}, {"subjectId": 1, "triggers": 1})
    }
    versiones: dict = {}
    async for v in await db().grade_versions.aggregate(
        [{"$match": {"studentId": sid, "anioLectivo": anio, "cambios.0": {"$exists": True}}}, {"$group": {"_id": {"s": "$subjectId", "a": "$aporte"}, "n": {"$sum": 1}}}]
    ):
        versiones.setdefault(v["_id"]["s"], {})[v["_id"]["a"]] = v["n"]

    out = []
    for subj_id, gs in por_asig.items():
        subj = subjects.get(subj_id, {})
        tipo = subj.get("tipo", "ANUAL")
        out.append(
            {
                "subjectId": subj_id,
                "asignatura": subj.get("nombre", "—"),
                "tipo": tipo,
                **evolucion_asignatura(tipo, gs, triggers.get(subj_id, []), versiones.get(subj_id, {}), umbral),
            }
        )
    out.sort(key=lambda a: a["asignatura"])
    return out


@router.get("/students/{student_id}/evolucion")
async def student_evolution(student_id: str, _: Reader):
    s = await db().students.find_one({"_id": oid(student_id)}, {"representantes": 0})
    if not s:
        raise HTTPException(404, "Alumno no encontrado")
    umbral = float((await get_params(s["anioLectivo"]))["umbral"])
    asignaturas = await _evolucion(s, umbral)

    # Otros años lectivos del mismo alumno (mismo código de alumno de Esemtia).
    anios = []
    otros = await db().students.find({"alumnoId": s["alumnoId"]}, {"representantes": 0}).sort("anioLectivo", 1).to_list(None)
    for o in otros:
        asig = asignaturas if o["_id"] == s["_id"] else await _evolucion(o, umbral)
        anios.append(
            {
                "anioLectivo": o["anioLectivo"],
                "studentId": o["_id"],
                "curso": o.get("curso", {}),
                "actual": o["_id"] == s["_id"],
                "resumen": resumen_anio(asig, umbral),
                "asignaturas": [
                    {"asignatura": a["asignatura"], "promedioAportes": a["anual"]["promedioAportes"], "bajos": a["anual"]["bajos"], "fase": a["anual"]["fase"]}
                    for a in asig
                ],
            }
        )
    prev = None
    for a in anios:  # comparación año contra año
        p = a["resumen"]["promedioAportes"]
        a["delta"], a["tendencia"] = delta(prev, p), tendencia(prev, p)
        prev = p if p is not None else prev

    return jsonable(
        {
            "anioLectivo": s["anioLectivo"],
            "umbral": umbral,
            "asignaturas": asignaturas,
            "resumen": resumen_anio(asignaturas, umbral),
            "anios": anios,
            "notaTrimestralPendiente": True,
        }
    )


@router.get("/students/{student_id}/versiones")
async def student_grade_versions(student_id: str, _: Reader, subjectId: str | None = None, aporte: int | None = None):
    """Historial de notas reemplazadas al volver a cargar un aporte."""
    q: dict = {"studentId": oid(student_id), "cambios.0": {"$exists": True}}  # solo correcciones reales
    if subjectId:
        q["subjectId"] = oid(subjectId)
    if aporte:
        q["aporte"] = aporte
    docs = await db().grade_versions.find(q).sort("reemplazadoEn", -1).limit(200).to_list(None)
    return jsonable(docs)


def _nbajos(umbral: float) -> dict:
    return {"$size": {"$filter": {"input": {"$ifNull": ["$insumos", []]}, "cond": {"$and": [{"$ne": ["$$this.valor", None]}, {"$lt": ["$$this.valor", umbral]}]}}}}


def _bajo(campo: str, umbral: float) -> dict:
    # Mongo ordena null por debajo de los números: hay que excluirlo explícitamente.
    return {"$cond": [{"$and": [{"$ne": [campo, None]}, {"$lt": [campo, umbral]}]}, 1, 0]}


def _stats(d: dict) -> dict:
    n = d["n"]
    return {
        "promedio": round(d["prom"], 2) if d.get("prom") is not None else None,
        "alumnos": n,
        "bajoUmbral": d["bajo"],
        "pctBajoUmbral": round(100 * d["bajo"] / n, 1) if n else None,
        **({"insumosBajos": d["ib"]} if "ib" in d else {}),
    }


def _con_tendencia(serie: dict[str, dict]) -> dict[str, dict]:
    prev = None
    for k in sorted(serie, key=int):
        p = serie[k]["promedio"]
        serie[k]["delta"], serie[k]["tendencia"] = delta(prev, p), tendencia(prev, p)
        prev = p if p is not None else prev
    return serie


@router.get("/reports/comparativo")
async def course_comparison(
    _: Reader, anio: AnioQ, nivel: str | None = None, grado: str | None = None, curso: str | None = None
):
    """Por asignatura: promedio de aportes y % de alumnos bajo el umbral, por aporte y por trimestre."""
    umbral = float((await get_params(anio))["umbral"])
    codes = [curso] if curso else await course_codes(nivel, grado, anio)
    match: dict = {"anioLectivo": anio}
    alumnos_total = None
    if codes is not None:
        sids = [x["_id"] async for x in db().students.find({"anioLectivo": anio, "curso.codigo": {"$in": codes}}, {"_id": 1})]
        match["studentId"] = {"$in": sids}
        alumnos_total = len(sids)
    else:
        alumnos_total = await db().students.count_documents({"anioLectivo": anio})

    base = [{"$match": match}, {"$project": {"subjectId": 1, "studentId": 1, "aporte": 1, "trimestre": 1, "nota": 1, "nb": _nbajos(umbral)}}]
    por_aporte_grp = {"prom": {"$avg": "$nota"}, "n": {"$sum": 1}, "bajo": {"$sum": _bajo("$nota", umbral)}, "ib": {"$sum": "$nb"}}
    # Trimestre: primero el promedio de cada alumno en sus 2 aportes, luego el agregado.
    trim_alumno = [
        {"$match": {"trimestre": {"$ne": None}}},
        {"$group": {"_id": {"s": "$subjectId", "st": "$studentId", "t": "$trimestre"}, "p": {"$avg": "$nota"}, "nb": {"$sum": "$nb"}}},
    ]
    pipeline = base + [
        {
            "$facet": {
                "aporte": [{"$group": {"_id": {"s": "$subjectId", "a": "$aporte"}, **por_aporte_grp}}],
                "aporteTotal": [{"$group": {"_id": "$aporte", **por_aporte_grp}}],
                "trim": trim_alumno
                + [{"$group": {"_id": {"s": "$_id.s", "t": "$_id.t"}, "prom": {"$avg": "$p"}, "n": {"$sum": 1}, "bajo": {"$sum": _bajo("$p", umbral)}, "ib": {"$sum": "$nb"}}}],
                "trimTotal": trim_alumno
                + [{"$group": {"_id": "$_id.t", "prom": {"$avg": "$p"}, "n": {"$sum": 1}, "bajo": {"$sum": _bajo("$p", umbral)}, "ib": {"$sum": "$nb"}}}],
                "alumnos": [{"$group": {"_id": "$studentId"}}, {"$count": "n"}],
            }
        }
    ]
    res = (await (await db().grades.aggregate(pipeline)).to_list(None))[0]

    filas: dict = {}
    for d in res["aporte"]:
        filas.setdefault(d["_id"]["s"], {"aportes": {}, "trimestres": {}})["aportes"][str(d["_id"]["a"])] = _stats(d)
    for d in res["trim"]:
        filas.setdefault(d["_id"]["s"], {"aportes": {}, "trimestres": {}})["trimestres"][str(d["_id"]["t"])] = _stats(d)
    subjects = {s["_id"]: s async for s in db().subjects.find({"_id": {"$in": list(filas)}})}
    asignaturas = []
    for sid, f in filas.items():
        s = subjects.get(sid, {})
        asignaturas.append(
            {
                "subjectId": sid,
                "asignatura": s.get("nombre", "—"),
                "tipo": s.get("tipo", "ANUAL"),
                "aportes": _con_tendencia(f["aportes"]),
                "trimestres": _con_tendencia(f["trimestres"]),
            }
        )
    asignaturas.sort(key=lambda a: a["asignatura"])
    aportes_cargados = sorted({d["_id"] for d in res["aporteTotal"]})
    return jsonable(
        {
            "anioLectivo": anio,
            "umbral": umbral,
            "alumnos": alumnos_total,
            "alumnosConNotas": res["alumnos"][0]["n"] if res["alumnos"] else 0,
            "aportesCargados": aportes_cargados,
            "asignaturas": asignaturas,
            "total": {
                "aportes": _con_tendencia({str(d["_id"]): _stats(d) for d in res["aporteTotal"]}),
                "trimestres": _con_tendencia({str(d["_id"]): _stats(d) for d in res["trimTotal"]}),
            },
            "notaTrimestralPendiente": True,
        }
    )
