"""Crea los usuarios fake (uno por rol) SOLO en la base de pruebas (sat_pruebas).

Uso: python -m scripts.seed_dev_users
"""

import asyncio

from app.core.db import ensure_indexes
from app.services.bootstrap import DEV_USERS, ensure_admin, seed_dev_users
from scripts._common import database_for


async def main() -> None:
    client, database = database_for("dev")
    try:
        await ensure_indexes(database)
        await ensure_admin(database)
        n = await seed_dev_users(database)
        print(f"[{database.name}] usuarios fake listos ({n} nuevos):")
        for email, nombre, rol in DEV_USERS:
            print(f"  {rol:15} {email}")
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
