"""Recalcula y gestiona las alertas (fase por alumno + asignatura + año lectivo)."""

from datetime import UTC, datetime, timedelta

from bson import ObjectId

from app.core.db import db
from app.domain.phase_engine import Insumo, compute_phase
from app.domain.phase_rules import CIERRE_MEDIO_ANIO
from app.services.rules_service import get_params, get_rules

DONE_STATES = {"CUMPLIDA", "NO_APLICA"}
ITEM_STATES = {"PENDIENTE", "CUMPLIDA", "NO_CUMPLIDA", "NO_REALIZADO", "NO_APLICA"}


def _new_items(items: list[dict]) -> list[dict]:
    return [
        {
            **it,
            "estado": "PENDIENTE",
            "observacion": "",
            "fechaEjecucion": None,
            "confirmadoPor": None,
            "confirmadoEn": None,
            "adjuntos": [],
        }
        for it in items
    ]


def phase_complete(phase: dict) -> bool:
    return all(it["estado"] in DONE_STATES for it in phase["items"] if it.get("obligatorio", True))


def alert_status(alert: dict) -> str:
    if alert.get("fase", 0) == 0 and "cierre" not in alert.get("fases", {}):
        return "SIN_ALERTA"
    vigentes = [p for p in alert.get("fases", {}).values() if p.get("vigente", True)]
    return "PENDIENTE" if any(not p["completa"] for p in vigentes) else "AL_DIA"


async def recompute(student_id: ObjectId, subject_id: ObjectId, anio: str) -> dict | None:
    d = db()
    params = await get_params()
    umbral = float(params["umbral"])
    subject = await d.subjects.find_one({"_id": subject_id})
    tipo = subject.get("tipo", "ANUAL")
    grades = await d.grades.find({"studentId": student_id, "subjectId": subject_id, "anioLectivo": anio}).to_list(None)
    insumos = [Insumo(g["aporte"], i["n"], float(i["valor"])) for g in grades for i in g.get("insumos", [])]

    # Sincroniza los insumos bajos (para registrar evidencia / decisión)
    lows = {(i.aporte, i.numero): i for i in insumos if i.valor < umbral}
    existing = await d.low_insumos.find({"studentId": student_id, "subjectId": subject_id, "anioLectivo": anio}).to_list(None)
    for li in existing:
        if (li["aporte"], li["insumo"]) not in lows:
            await d.low_insumos.delete_one({"_id": li["_id"]})
    now = datetime.now(UTC)
    for (ap, n), ins in lows.items():
        await d.low_insumos.update_one(
            {"studentId": student_id, "subjectId": subject_id, "anioLectivo": anio, "aporte": ap, "insumo": n},
            {
                "$set": {"valor": ins.valor, "actualizadoEn": now},
                "$setOnInsert": {"evidencia": "", "prediccion": None, "decision": None, "cuentaParaFase": True, "creadoEn": now},
            },
            upsert=True,
        )
    excluded = {
        (li["aporte"], li["insumo"])
        async for li in d.low_insumos.find(
            {"studentId": student_id, "subjectId": subject_id, "anioLectivo": anio, "cuentaParaFase": False}
        )
    }
    result = compute_phase(insumos, tipo, excluded, umbral)

    alert = await d.alerts.find_one({"studentId": student_id, "subjectId": subject_id, "anioLectivo": anio})
    if alert is None and result.fase == 0:
        return None
    student = await d.students.find_one({"_id": student_id})
    rules = (await get_rules())[tipo]
    fases: dict = (alert or {}).get("fases", {})
    for f in range(1, result.fase + 1):
        key = str(f)
        trig = [t for t in result.triggers if t.fase == f]
        if key not in fases:
            fases[key] = {
                "fase": f,
                "alcanzadaEn": now,
                "items": _new_items(rules.get(key, [])),
            }
        if trig:
            t = trig[0]
            fases[key]["origen"] = {"aporte": t.aporte, "insumo": t.insumo, "valor": t.valor}
    for key, ph in fases.items():
        if key == "cierre":
            continue
        ph["vigente"] = int(key) <= result.fase
        ph["completa"] = phase_complete(ph)

    # Cierre de asignatura de medio año: promedio < umbral tras el aporte 3
    if tipo == "MEDIO_ANIO":
        notas = [g["nota"] for g in grades if g.get("nota") is not None]
        has_ap3 = any(g["aporte"] == 3 for g in grades)
        if has_ap3 and notas and sum(notas) / len(notas) < umbral:
            if "cierre" not in fases:
                fases["cierre"] = {"fase": "cierre", "alcanzadaEn": now, "items": _new_items(CIERRE_MEDIO_ANIO)}
            fases["cierre"]["vigente"] = True
        elif "cierre" in fases:
            fases["cierre"]["vigente"] = False
        if "cierre" in fases:
            fases["cierre"]["completa"] = phase_complete(fases["cierre"])

    profesor = next((g.get("profesor") for g in sorted(grades, key=lambda g: g["aporte"], reverse=True) if g.get("profesor")), "")
    doc = {
        "studentId": student_id,
        "subjectId": subject_id,
        "anioLectivo": anio,
        "fase": result.fase,
        "totalBajos": result.total_bajos,
        "excluidos": len(result.excluidos),
        "tipo": tipo,
        "triggers": [t.__dict__ for t in result.triggers],
        "fases": fases,
        "alumno": student.get("nombreCompleto"),
        "alumnoId": student.get("alumnoId"),
        "curso": student.get("curso", {}).get("codigo"),
        "cursoNombre": student.get("curso", {}).get("nombre"),
        "asignatura": subject.get("nombre"),
        "docente": profesor,
        "actualizadoEn": now,
    }
    doc["estado"] = alert_status(doc)
    await d.alerts.update_one(
        {"studentId": student_id, "subjectId": subject_id, "anioLectivo": anio},
        {"$set": doc, "$setOnInsert": {"creadoEn": now}},
        upsert=True,
    )
    return await d.alerts.find_one({"studentId": student_id, "subjectId": subject_id, "anioLectivo": anio})


def annotate(alert: dict, params: dict) -> dict:
    """Agrega banderas calculadas: fases vencidas (sin confirmar > N días) e inobservancia."""
    limit = timedelta(days=int(params.get("diasInobservancia", 8)))
    now = datetime.now(UTC)
    vencidas, inobservancia = [], []
    fases = alert.get("fases", {})
    numeric = sorted((int(k), v) for k, v in fases.items() if k != "cierre" and v.get("vigente", True))
    for n, ph in numeric:
        if not ph["completa"]:
            reached = ph.get("alcanzadaEn")
            if reached and now - reached > limit:
                vencidas.append(n)
            # Inobservancia: el alumno alcanzó una fase posterior DESPUÉS del plazo de esta fase sin que se cumpliera.
            # (Fases alcanzadas en la misma carga no cuentan: el docente no tuvo tiempo de actuar.)
            if reached and any(m > n and p.get("alcanzadaEn") and p["alcanzadaEn"] - reached > limit for m, p in numeric):
                inobservancia.append(n)
    alert["fasesVencidas"] = vencidas
    alert["inobservancia"] = inobservancia
    return alert


async def update_item(alert_id: ObjectId, fase: str, key: str, data: dict, user_email: str) -> dict:
    d = db()
    alert = await d.alerts.find_one({"_id": alert_id})
    if not alert or fase not in alert.get("fases", {}):
        raise KeyError("Alerta o fase no encontrada")
    ph = alert["fases"][fase]
    item = next((i for i in ph["items"] if i["key"] == key), None)
    if item is None:
        raise KeyError("Ítem no encontrado")
    if data.get("estado") and data["estado"] not in ITEM_STATES:
        raise ValueError("Estado inválido")
    for k in ("estado", "observacion", "fechaEjecucion"):
        if k in data and data[k] is not None:
            item[k] = data[k]
    if data.get("adjunto"):
        item.setdefault("adjuntos", []).append(data["adjunto"])
    item["confirmadoPor"] = user_email
    item["confirmadoEn"] = datetime.now(UTC)
    ph["completa"] = phase_complete(ph)
    alert["estado"] = alert_status(alert)
    await d.alerts.update_one(
        {"_id": alert_id}, {"$set": {f"fases.{fase}": ph, "estado": alert["estado"], "actualizadoEn": datetime.now(UTC)}}
    )
    return await d.alerts.find_one({"_id": alert_id})


REANALIZABLE = {"CUMPLIDA", "NO_CUMPLIDA", "NO_REALIZADO", "NO_APLICA"}


async def reopen_phase(alert_id: ObjectId, fase: str, motivo: str, keys: list[str] | None, user_email: str) -> tuple[dict, list[str]]:
    """Vuelve a analizar una fase: los ítems ya confirmados (o los indicados en `keys`) regresan a PENDIENTE.

    La confirmación anterior (estado, fechas, quién, observación y anexos) se conserva en `historial` del ítem,
    y la reapertura queda registrada en `reaperturas` de la fase.
    """
    d = db()
    alert = await d.alerts.find_one({"_id": alert_id})
    if not alert or fase not in alert.get("fases", {}):
        raise KeyError("Alerta o fase no encontrada")
    ph = alert["fases"][fase]
    if not ph.get("vigente", True):
        raise ValueError("La fase está anulada; no se puede volver a analizar")
    if keys:
        unknown = set(keys) - {i["key"] for i in ph["items"]}
        if unknown:
            raise KeyError(f"Ítem no encontrado: {', '.join(sorted(unknown))}")
    now = datetime.now(UTC)
    reabiertos: list[str] = []
    for it in ph["items"]:
        if (keys and it["key"] not in keys) or it.get("estado") not in REANALIZABLE:
            continue
        it.setdefault("historial", []).append(
            {
                "estado": it.get("estado"),
                "observacion": it.get("observacion", ""),
                "fechaEjecucion": it.get("fechaEjecucion"),
                "confirmadoPor": it.get("confirmadoPor"),
                "confirmadoEn": it.get("confirmadoEn"),
                "adjuntos": it.get("adjuntos", []),
                "reabiertoPor": user_email,
                "reabiertoEn": now,
                "motivo": motivo,
            }
        )
        it.update(estado="PENDIENTE", observacion="", fechaEjecucion=None, confirmadoPor=None, confirmadoEn=None, adjuntos=[])
        reabiertos.append(it["key"])
    if not reabiertos:
        raise ValueError("No hay acciones confirmadas que volver a analizar en esta fase")
    ph.setdefault("reaperturas", []).append({"por": user_email, "en": now, "motivo": motivo, "items": reabiertos})
    ph["completa"] = phase_complete(ph)
    alert["estado"] = alert_status(alert)
    await d.alerts.update_one({"_id": alert_id}, {"$set": {f"fases.{fase}": ph, "estado": alert["estado"], "actualizadoEn": now}})
    return await d.alerts.find_one({"_id": alert_id}), reabiertos
