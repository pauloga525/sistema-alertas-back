"""Copia la data de una base a otra para tener la misma información en pruebas y producción.

NO copia usuarios (allowed_users) ni auditoría: cada base mantiene sus propios accesos.
Por seguridad, escribir en producción exige --confirmar-produccion.

Uso:
  python -m scripts.clone_db --from prod --to dev
  python -m scripts.clone_db --from dev --to prod --confirmar-produccion
"""

import argparse
import asyncio

from app.core.db import ensure_indexes
from scripts._common import database_for

COLLECTIONS = ["students", "subjects", "grades", "grade_uploads", "grade_upload_rows", "low_insumos", "alerts", "settings", "ml_models", "fs.files", "fs.chunks"]


async def main(src: str, dst: str) -> None:
    c1, s = database_for(src)
    c2, d = database_for(dst)
    try:
        for name in COLLECTIONS:
            await d[name].delete_many({})
            batch, total = [], 0
            async for doc in s[name].find():
                batch.append(doc)
                if len(batch) == 1000:
                    await d[name].insert_many(batch)
                    total += len(batch)
                    batch = []
            if batch:
                await d[name].insert_many(batch)
                total += len(batch)
            print(f"  {name:15} {total}")
        await ensure_indexes(d)
        print(f"Copiado {s.name} -> {d.name}. Nota: los modelos ML (.joblib) se regeneran con 'Reentrenar' en la base destino.")
        await d.ml_models.update_many({}, {"$set": {"activo": False}})
    finally:
        await c1.close()
        await c2.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="src", choices=["dev", "prod"], required=True)
    ap.add_argument("--to", dest="dst", choices=["dev", "prod"], required=True)
    ap.add_argument("--confirmar-produccion", action="store_true")
    a = ap.parse_args()
    if a.src == a.dst:
        raise SystemExit("Origen y destino deben ser distintos")
    if a.dst == "prod" and not a.confirmar_produccion:
        raise SystemExit("Para sobrescribir PRODUCCIÓN agregue --confirmar-produccion")
    asyncio.run(main(a.src, a.dst))
