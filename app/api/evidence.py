"""Evidencias de insumos bajos + predicción del modelo local + decisión humana (Sí/No)."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.common import jsonable, oid
from app.core.audit import audit
from app.core.db import db
from app.core.roles import OPERATORS, Role
from app.core.security import CurrentUser, require_roles
from app.services.alerts_service import recompute
from app.services.classifier import anonymize, classifier
from app.services.rules_service import get_params
from app.services.school_years import AnioQ, exigir_abierto

router = APIRouter(prefix="/api", tags=["evidencias"])
Operator = Annotated[CurrentUser, Depends(require_roles(*OPERATORS))]
Reader = Annotated[CurrentUser, Depends(require_roles(*Role))]
Admin = Annotated[CurrentUser, Depends(require_roles(Role.ADMIN))]


class TextIn(BaseModel):
    texto: str = Field(min_length=3, max_length=4000)


class DecisionIn(BaseModel):
    valido: bool
    texto: str | None = Field(default=None, max_length=4000)
    comentario: str = ""


@router.get("/evidence")
async def list_low_insumos(_: Reader, anio: AnioQ, pendientes: bool = True, page: int = 1, size: int = 50):
    f: dict = {"anioLectivo": anio}
    if pendientes:
        f["decision"] = None
    total = await db().low_insumos.count_documents(f)
    docs = await db().low_insumos.find(f).sort("creadoEn", -1).skip((page - 1) * size).limit(min(size, 200)).to_list(None)
    sids = {d["studentId"] for d in docs}
    subs = {d["subjectId"] for d in docs}
    students = {s["_id"]: s for s in await db().students.find({"_id": {"$in": list(sids)}}, {"nombreCompleto": 1, "curso.codigo": 1}).to_list(None)}
    subjects = {s["_id"]: s["nombre"] for s in await db().subjects.find({"_id": {"$in": list(subs)}}).to_list(None)}
    for d in docs:
        st = students.get(d["studentId"], {})
        d["alumno"] = st.get("nombreCompleto")
        d["curso"] = st.get("curso", {}).get("codigo")
        d["asignatura"] = subjects.get(d["subjectId"])
    return {"total": total, "items": jsonable(docs)}


@router.post("/evidence/predict")
async def predict_only(body: TextIn, _: Reader):
    params = await get_params()
    return await classifier.predict(body.texto, float(params["umbralConfianzaModelo"]))


@router.post("/evidence/{low_id}/analyze")
async def analyze(low_id: str, body: TextIn, user: Operator):
    li = await db().low_insumos.find_one({"_id": oid(low_id)})
    if not li:
        raise HTTPException(404, "Insumo no encontrado")
    await exigir_abierto(li["anioLectivo"])
    params = await get_params()
    pred = await classifier.predict(body.texto, float(params["umbralConfianzaModelo"]))
    await db().low_insumos.update_one(
        {"_id": li["_id"]},
        {"$set": {"evidencia": anonymize(body.texto), "prediccion": {**pred, "en": datetime.now(UTC), "por": user.email}}},
    )
    return pred


@router.post("/evidence/{low_id}/decision")
async def decide(low_id: str, body: DecisionIn, user: Operator):
    """Decisión final humana: valido=True -> cuenta para fase; False -> no cuenta (la fase se recalcula)."""
    li = await db().low_insumos.find_one({"_id": oid(low_id)})
    if not li:
        raise HTTPException(404, "Insumo no encontrado")
    await exigir_abierto(li["anioLectivo"])
    anterior = li.get("decision")
    comentario = body.comentario.strip()
    if anterior and len(comentario) < 5:
        raise HTTPException(400, "Para corregir una decisión ya tomada indique el motivo (mínimo 5 caracteres)")
    sets: dict = {}
    if body.texto:
        sets["evidencia"] = anonymize(body.texto)
    if not li.get("prediccion") and (body.texto or li.get("evidencia")):
        params = await get_params()
        sets["prediccion"] = await classifier.predict(body.texto or li["evidencia"], float(params["umbralConfianzaModelo"]))
    pred = sets.get("prediccion") or li.get("prediccion")
    coincide = None if not pred else pred["valido"] == body.valido
    sets.update(
        {
            "decision": {"valido": body.valido, "por": user.email, "en": datetime.now(UTC), "comentario": comentario},
            "cuentaParaFase": body.valido,
            "coincideConModelo": coincide,
        }
    )
    upd: dict = {"$set": sets}
    if anterior:  # corrección: la decisión previa queda en el historial
        upd["$push"] = {"historialDecisiones": {**anterior, "reemplazadaPor": user.email, "reemplazadaEn": datetime.now(UTC), "motivo": comentario}}
    await db().low_insumos.update_one({"_id": li["_id"]}, upd)
    alert = await recompute(li["studentId"], li["subjectId"], li["anioLectivo"])
    accion = "corregir_decision_evidencia" if anterior else "decision_evidencia"
    await audit(user.email, accion, "low_insumos", low_id, {"valido": body.valido, "anterior": anterior and anterior.get("valido"), "coincideConModelo": coincide})
    return {"ok": True, "coincideConModelo": coincide, "faseActual": alert["fase"] if alert else 0}


# ---------- Modelo ----------


@router.get("/ml/models")
async def list_models(_: Admin):
    docs = await db().ml_models.find().sort("creadoEn", -1).to_list(None)
    agree = await db().low_insumos.count_documents({"coincideConModelo": True})
    disagree = await db().low_insumos.count_documents({"coincideConModelo": False})
    return {"modelos": jsonable(docs), "coincidencias": agree, "discrepancias": disagree}


@router.post("/ml/retrain")
async def retrain(admin: Admin):
    res = await classifier.retrain(admin.email)
    await audit(admin.email, "reentrenar_modelo", "ml_models", res["version"], res["metricas"])
    return res


@router.post("/ml/models/{version}/activate")
async def activate(version: str, admin: Admin):
    try:
        await classifier.activate(version)
    except KeyError as e:
        raise HTTPException(404, str(e))
    await audit(admin.email, "activar_modelo", "ml_models", version)
    return {"ok": True}
