"""Importa el Excel de alumnos/representantes a la base indicada.

Uso:
  python -m scripts.import_students --env dev  --file "../../../Almunos listados/Alumnos(2026-2027).xlsx"
  python -m scripts.import_students --env prod --file "...xlsx"
  python -m scripts.import_students --env both --file "...xlsx"   # misma data en pruebas y producción
"""

import argparse
import asyncio

from app.core.config import get_settings
from app.core.db import ensure_indexes
from app.services.bootstrap import ensure_admin
from app.services.importer import import_students
from app.services.school_years import ensure_school_years
from scripts._common import database_for


async def run(env: str, path: str, anio: str, retirados: bool = False) -> None:
    client, database = database_for(env)
    try:
        await ensure_indexes(database)
        await ensure_admin(database)
        await ensure_school_years(database)
        y = await database.school_years.find_one({"codigo": anio})
        if y and y["estado"] == "CERRADO":
            print(f"[{database.name}] El año lectivo {anio} está cerrado: no se importa nada")
            return
        res = await import_students(database, path, anio, marcar_retirados=retirados)
        print(f"[{database.name}] {res}")
    finally:
        await client.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", choices=["dev", "prod", "both"], required=True)
    ap.add_argument("--file", required=True)
    ap.add_argument("--anio", default=None, help="Año lectivo, por defecto ACADEMIC_YEAR del .env")
    ap.add_argument("--marcar-retirados", action="store_true", help="Marca RETIRADO a quien ya no está en el Excel (no borra nada)")
    a = ap.parse_args()
    anio = a.anio or get_settings().academic_year
    for env in (["dev", "prod"] if a.env == "both" else [a.env]):
        asyncio.run(run(env, a.file, anio, a.marcar_retirados))
