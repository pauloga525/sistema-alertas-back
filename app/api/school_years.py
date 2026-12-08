"""Administración de años lectivos (crear el siguiente, ajustar meses, cerrar de forma definitiva)."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.core.audit import audit
from app.core.db import db
from app.core.roles import Role
from app.core.security import CurrentUser, require_roles
from app.services import school_years as sy
from app.services.rules_service import get_params

router = APIRouter(prefix="/api/school-years", tags=["años lectivos"])
Reader = Annotated[CurrentUser, Depends(require_roles(*Role))]
Admin = Annotated[CurrentUser, Depends(require_roles(Role.ADMIN))]


class NuevoAnio(BaseModel):
    mesInicio: int
    mesFin: int
    anioInicio: int | None = None  # solo para el primer año; después siempre es el siguiente al último


class Meses(BaseModel):
    mesInicio: int
    mesFin: int


class Cierre(BaseModel):
    confirmar: str


async def _resumen(cod: str) -> dict:
    d = db()
    return {
        "alumnos": await d.students.count_documents({"anioLectivo": cod}),
        "retirados": await d.students.count_documents({"anioLectivo": cod, "estado": "RETIRADO"}),
        "notas": await d.grades.count_documents({"anioLectivo": cod}),
        "cargas": await d.grade_uploads.count_documents({"anioLectivo": cod, "estado": "PROCESADA"}),
        "cargasPendientes": await d.grade_uploads.count_documents({"anioLectivo": cod, "estado": "PREVIA"}),
        "alertas": await d.alerts.count_documents({"anioLectivo": cod, "fase": {"$gt": 0}}),
    }


@router.get("")
async def list_years(_: Reader, resumen: bool = False):
    anios = await sy.listar()
    vig = sy.elegir_vigente(anios)
    for y in anios:
        y["vigente"] = vig is not None and y["codigo"] == vig["codigo"]
        if resumen:
            y["resumen"] = await _resumen(y["codigo"])
    return {"vigente": vig["codigo"] if vig else None, "anios": [_json(y) for y in anios]}


def _json(y: dict) -> dict:
    return {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in y.items()}


@router.post("", status_code=201)
async def create_year(body: NuevoAnio, admin: Admin):
    sy.validar_meses(body.mesInicio, body.mesFin)
    ultimo = await db().school_years.find_one({}, sort=[("anioInicio", -1)])
    if ultimo:
        anio_inicio = ultimo["anioInicio"] + 1  # siempre el siguiente: 2026-2027 → 2027-2028
    elif body.anioInicio:
        anio_inicio = body.anioInicio
    else:
        raise HTTPException(400, "Indique el año de inicio")
    doc = {
        "codigo": sy.codigo(anio_inicio),
        "anioInicio": anio_inicio,
        "mesInicio": body.mesInicio,
        "mesFin": body.mesFin,
        "estado": sy.ABIERTO,
        "creadoEn": datetime.now(UTC),
        "creadoPor": admin.email,
    }
    await db().school_years.insert_one(doc)
    doc.pop("_id", None)
    await audit(admin.email, "crear_anio_lectivo", "school_years", doc["codigo"], {"mesInicio": body.mesInicio, "mesFin": body.mesFin})
    return _json(doc)


@router.patch("/{codigo}")
async def update_months(codigo: str, body: Meses, admin: Admin):
    await sy.exigir_abierto(codigo)
    sy.validar_meses(body.mesInicio, body.mesFin)
    await db().school_years.update_one({"codigo": codigo}, {"$set": {"mesInicio": body.mesInicio, "mesFin": body.mesFin}})
    await audit(admin.email, "editar_anio_lectivo", "school_years", codigo, body.model_dump())
    return _json(await sy.obtener(codigo))


@router.post("/{codigo}/cerrar")
async def close_year(codigo: str, body: Cierre, admin: Admin):
    """Cierre DEFINITIVO: el año queda de solo lectura y no se puede reabrir."""
    await sy.exigir_abierto(codigo)
    if body.confirmar.strip() != codigo:
        raise HTTPException(400, f"Escriba {codigo} para confirmar el cierre")
    pendientes = await db().grade_uploads.count_documents({"anioLectivo": codigo, "estado": {"$in": ["PREVIA", "ELIMINANDO"]}})
    if pendientes:
        raise HTTPException(409, f"Hay {pendientes} carga(s) de notas sin guardar en {codigo}: guárdelas o descártelas antes de cerrar")
    resumen = await _resumen(codigo)
    parametros = await get_params()
    res = await db().school_years.update_one(
        {"codigo": codigo, "estado": sy.ABIERTO},  # atómico: dos cierres simultáneos no se pisan
        {"$set": {"estado": sy.CERRADO, "cerradoEn": datetime.now(UTC), "cerradoPor": admin.email, "parametros": parametros, "resumenCierre": resumen}},
    )
    if not res.modified_count:
        raise HTTPException(409, f"El año lectivo {codigo} ya está cerrado")
    await audit(admin.email, "cerrar_anio_lectivo", "school_years", codigo, resumen)
    return _json(await sy.obtener(codigo))
