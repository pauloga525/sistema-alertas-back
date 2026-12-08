"""Unifica asignaturas escritas de distinta forma ("Mod. Soldadura" / "Mod Soldadura").

El backend ya lo hace al arrancar; este script permite revisar antes qué se fusionaría.

Uso:
  python -m scripts.unify_subjects --env dev --dry-run     # solo muestra el reporte
  python -m scripts.unify_subjects --env dev
  python -m scripts.unify_subjects --env prod
"""

import argparse
import asyncio
import json
import os


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", choices=["dev", "prod"], required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    # recompute() usa la base global: se apunta a la base elegida antes de importar la app.
    from app.core.config import DB_NAMES

    os.environ["MONGO_DB"] = DB_NAMES[a.env]
    from app.core.config import get_settings

    get_settings.cache_clear()
    from app.core.db import close, db
    from app.services.alerts_service import recompute
    from app.services.subjects_service import unify_subjects

    async def run() -> None:
        try:
            r = await unify_subjects(db(), dry_run=a.dry_run, recompute_fn=recompute)
            print(json.dumps(r, ensure_ascii=False, indent=2, default=str))
        finally:
            await close()

    asyncio.run(run())


if __name__ == "__main__":
    main()
