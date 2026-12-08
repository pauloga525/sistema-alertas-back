"""Checklist de fases configurable: por defecto el del instructivo, ADMIN puede sobrescribirlo."""

from app.core.db import db
from app.domain.phase_rules import default_rules


async def get_rules() -> dict:
    doc = await db().settings.find_one({"_id": "phase_rules"})
    return doc["rules"] if doc else default_rules()


async def set_rules(rules: dict) -> None:
    await db().settings.update_one({"_id": "phase_rules"}, {"$set": {"rules": rules}}, upsert=True)


async def reset_rules() -> None:
    await db().settings.delete_one({"_id": "phase_rules"})


DEFAULT_PARAMS = {"diasInobservancia": 8, "umbral": 7.0, "umbralConfianzaModelo": 0.65}


async def get_params(anio: str | None = None) -> dict:
    """Parámetros vigentes; para un año lectivo cerrado, los que estaban vigentes al cerrarlo."""
    if anio:
        y = await db().school_years.find_one({"codigo": anio, "estado": "CERRADO"}, {"parametros": 1})
        if y and y.get("parametros"):
            return {**DEFAULT_PARAMS, **y["parametros"]}
    doc = await db().settings.find_one({"_id": "params"}) or {}
    return {**DEFAULT_PARAMS, **{k: v for k, v in doc.items() if k != "_id"}}


async def set_params(params: dict) -> dict:
    clean = {k: params[k] for k in DEFAULT_PARAMS if k in params}
    await db().settings.update_one({"_id": "params"}, {"$set": clean}, upsert=True)
    return await get_params()
