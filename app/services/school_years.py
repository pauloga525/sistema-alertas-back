"""Años lectivos: el admin define en qué mes empieza y en qué mes del año siguiente termina.

Reglas:
- Código "AAAA-AAAA+1" (2026-2027, 2027-2028...). Cada año nuevo es el siguiente al último creado.
- Estado ABIERTO → se pueden subir notas, confirmar fases, decidir evidencias, importar alumnos.
- Estado CERRADO → solo lectura. Un año cerrado NO se puede volver a abrir.
- Al cerrar se congelan los parámetros (umbral, días de inobservancia) para que los reportes históricos
  no cambien si luego se modifican.
- Año vigente: el año abierto cuyo rango de meses contiene la fecha de hoy; si ninguno, el abierto más
  reciente; si todos están cerrados, el más reciente.
"""

from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Query

from app.core.config import get_settings
from app.core.db import db

ABIERTO, CERRADO = "ABIERTO", "CERRADO"
MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
# Valores iniciales si la base no tiene años (el admin los ajusta en Administración).
MES_INICIO_DEFECTO, MES_FIN_DEFECTO = 9, 7


def codigo(anio_inicio: int) -> str:
    return f"{anio_inicio}-{anio_inicio + 1}"


def _desde_codigo(cod: str) -> int:
    try:
        a, b = (int(x) for x in cod.split("-"))
    except ValueError:
        raise ValueError(f"Año lectivo inválido: {cod}")
    if b != a + 1:
        raise ValueError(f"Año lectivo inválido: {cod}")
    return a


def validar_meses(mes_inicio: int, mes_fin: int) -> None:
    if not (1 <= mes_inicio <= 12 and 1 <= mes_fin <= 12):
        raise HTTPException(400, "Los meses deben estar entre 1 y 12")
    # termina en el año siguiente: un rango de más de 12 meses no tiene sentido
    if mes_fin >= mes_inicio:
        raise HTTPException(400, "El año lectivo termina en el año siguiente: el mes de fin debe ser anterior al mes de inicio")


def contiene(y: dict, hoy: date) -> bool:
    ini = (y["anioInicio"], y["mesInicio"])
    fin = (y["anioInicio"] + 1, y["mesFin"])
    return ini <= (hoy.year, hoy.month) <= fin


async def ensure_school_years(d=None) -> None:
    """Si no hay años lectivos, crea el de la configuración (ACADEMIC_YEAR) abierto."""
    d = d if d is not None else db()
    await d.school_years.create_index("codigo", unique=True)
    if await d.school_years.count_documents({}):
        return
    cod = get_settings().academic_year
    a = _desde_codigo(cod)
    await d.school_years.update_one(
        {"codigo": cod},
        {
            "$setOnInsert": {
                "codigo": cod,
                "anioInicio": a,
                "mesInicio": MES_INICIO_DEFECTO,
                "mesFin": MES_FIN_DEFECTO,
                "estado": ABIERTO,
                "creadoEn": datetime.now(UTC),
                "creadoPor": "sistema",
            }
        },
        upsert=True,
    )


async def listar() -> list[dict]:
    return await db().school_years.find({}, {"_id": 0}).sort("anioInicio", -1).to_list(None)


def elegir_vigente(anios: list[dict], hoy: date | None = None) -> dict | None:
    if not anios:
        return None
    hoy = hoy or datetime.now(UTC).date()
    abiertos = sorted((y for y in anios if y["estado"] == ABIERTO), key=lambda y: y["anioInicio"])
    for y in abiertos:
        if contiene(y, hoy):
            return y
    if abiertos:
        return abiertos[-1]
    return max(anios, key=lambda y: y["anioInicio"])


async def vigente() -> dict:
    y = elegir_vigente(await listar())
    if y is None:
        await ensure_school_years()
        y = elegir_vigente(await listar())
    return y  # type: ignore[return-value]


async def obtener(cod: str) -> dict:
    y = await db().school_years.find_one({"codigo": cod}, {"_id": 0})
    if not y:
        raise HTTPException(404, f"El año lectivo {cod} no existe")
    return y


async def resolver(cod: str | None) -> str:
    return (await obtener(cod))["codigo"] if cod else (await vigente())["codigo"]


async def exigir_abierto(cod: str) -> dict:
    y = await obtener(cod)
    if y["estado"] != ABIERTO:
        raise HTTPException(409, f"El año lectivo {cod} está cerrado: sus datos son de solo lectura")
    return y


async def esta_cerrado(cod: str) -> bool:
    y = await db().school_years.find_one({"codigo": cod}, {"estado": 1})
    return bool(y) and y["estado"] == CERRADO


# ----- dependencias FastAPI -----


async def anio_param(anio: str | None = Query(None, description="Año lectivo (por defecto el vigente)")) -> str:
    return await resolver(anio)


async def anio_abierto_param(anio: str | None = Query(None, description="Año lectivo (por defecto el vigente)")) -> str:
    cod = await resolver(anio)
    await exigir_abierto(cod)
    return cod


AnioQ = Annotated[str, Depends(anio_param)]
AnioAbiertoQ = Annotated[str, Depends(anio_abierto_param)]
