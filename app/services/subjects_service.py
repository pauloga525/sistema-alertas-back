"""Unificación de asignaturas escritas de distinta forma por la plataforma.

`subject_key` ignora mayúsculas, tildes, puntos, barras, paréntesis y espacios. `unify_subjects` agrupa las
asignaturas existentes por esa clave y fusiona cada grupo en una sola (la que tiene más notas): mueve notas,
insumos bajos (con su evidencia/decisión) y alertas (con su checklist), y recalcula las fases afectadas.
Es idempotente: si no hay nada que fusionar solo actualiza la clave guardada. Se ejecuta al arrancar el backend
y también con `python -m scripts.unify_subjects`.
"""

import logging
from collections import defaultdict
from datetime import UTC, datetime

from pymongo.errors import DuplicateKeyError

from app.core.text import subject_key

log = logging.getLogger("sat.subjects")
_MIN = datetime.min.replace(tzinfo=UTC)


def _ts(doc: dict, field: str) -> datetime:
    v = doc.get(field)
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=UTC)
    return _MIN


def _confirmados(alert: dict) -> int:
    return sum(
        1 for f in alert.get("fases", []) for it in f.get("items", []) if it.get("estado") and it["estado"] != "PENDIENTE"
    )


async def _move(coll, doc: dict, target_id, prefer_new) -> bool:
    """Cambia subjectId de `doc` a `target_id`. Si ya existe el equivalente en la asignatura destino,
    `prefer_new(doc, existente)` decide cuál se conserva. Devuelve True si hubo conflicto."""
    try:
        await coll.update_one({"_id": doc["_id"]}, {"$set": {"subjectId": target_id}})
        return False
    except DuplicateKeyError:
        q = {k: doc[k] for k in ("studentId", "anioLectivo", "aporte", "insumo") if k in doc}
        existing = await coll.find_one({**q, "subjectId": target_id})
        if existing and prefer_new(doc, existing):
            await coll.delete_one({"_id": existing["_id"]})
            await coll.update_one({"_id": doc["_id"]}, {"$set": {"subjectId": target_id}})
        else:
            await coll.delete_one({"_id": doc["_id"]})
        return True


async def unify_subjects(d, dry_run: bool = False, recompute_fn=None) -> dict:
    """Fusiona asignaturas equivalentes en la base `d`. `recompute_fn(studentId, subjectId, anio)` recalcula fases."""
    subjects = await d.subjects.find().to_list(None)
    groups: dict[str, list[dict]] = defaultdict(list)
    for s in subjects:
        groups[subject_key(s["nombre"])].append(s)

    report = {"asignaturas": len(subjects), "fusionadas": [], "conflictos": 0, "clavesActualizadas": 0}
    afectados: set[tuple] = set()
    for key, members in groups.items():
        if len(members) > 1:
            counts = {m["_id"]: await d.grades.count_documents({"subjectId": m["_id"]}) for m in members}
            members.sort(key=lambda m: (-counts[m["_id"]], _ts(m, "creadoEn")))
            canon, others = members[0], members[1:]
            tipos = {m.get("tipo", "ANUAL") for m in members}
            report["fusionadas"].append(
                {
                    "queda": canon["nombre"],
                    "seUnen": [o["nombre"] for o in others],
                    "notasMovidas": sum(counts[o["_id"]] for o in others),
                    "avisoTipo": f"tipos distintos {sorted(tipos)}; queda {canon.get('tipo', 'ANUAL')}" if len(tipos) > 1 else None,
                }
            )
            if dry_run:
                continue
            for o in others:
                async for g in d.grades.find({"subjectId": o["_id"]}):
                    afectados.add((g["studentId"], g["anioLectivo"], canon["_id"]))
                    report["conflictos"] += await _move(
                        d.grades, g, canon["_id"],
                        lambda new, old: _ts(new, "actualizadoEn") > _ts(old, "actualizadoEn"),
                    )
                async for li in d.low_insumos.find({"subjectId": o["_id"]}):
                    report["conflictos"] += await _move(
                        d.low_insumos, li, canon["_id"], lambda new, old: new.get("decision") is not None and old.get("decision") is None
                    )
                async for a in d.alerts.find({"subjectId": o["_id"]}):
                    afectados.add((a["studentId"], a["anioLectivo"], canon["_id"]))
                    report["conflictos"] += await _move(d.alerts, a, canon["_id"], lambda new, old: _confirmados(new) > _confirmados(old))
                await d.grade_uploads.update_many({"subjectId": o["_id"]}, {"$set": {"subjectId": canon["_id"]}})
                await d.subjects.delete_one({"_id": o["_id"]})
            members = [canon]
        s = members[0]
        if s.get("nombreNormalizado") != key and not dry_run:
            await d.subjects.update_one({"_id": s["_id"]}, {"$set": {"nombreNormalizado": key}})
            report["clavesActualizadas"] += 1

    if recompute_fn and afectados:
        for sid, anio, subj in afectados:
            await recompute_fn(sid, subj, anio)
    report["alertasRecalculadas"] = len(afectados)
    if report["fusionadas"]:
        log.info("Asignaturas unificadas: %s", [(f["queda"], f["seUnen"]) for f in report["fusionadas"]])
    return report
