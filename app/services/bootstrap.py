from datetime import UTC, datetime

from app.core.config import get_settings

# Usuarios fake: solo se crean en la base de PRUEBAS (APP_ENV=dev). Se marcan con fake=True y
# solo ellos pueden usar /api/auth/dev-login, que en prod ni siquiera existe.
DEV_USERS = [
    ("admin.dev@uets.edu.ec", "Admin (fake)", "ADMIN"),
    ("rector.dev@uets.edu.ec", "Rector (fake)", "RECTORADO"),
    ("vicerrector1.dev@uets.edu.ec", "Vicerrector 1 (fake)", "VICERRECTORADO"),
    ("vicerrector2.dev@uets.edu.ec", "Vicerrector 2 (fake)", "VICERRECTORADO"),
    ("vicerrector3.dev@uets.edu.ec", "Vicerrector 3 (fake)", "VICERRECTORADO"),
    ("dece.dev@uets.edu.ec", "DECE (fake)", "DECE"),
    ("dpei.dev@uets.edu.ec", "DPEI (fake)", "DPEI"),
]


async def ensure_admin(database) -> None:
    s = get_settings()
    await database.allowed_users.update_one(
        {"email": s.admin_email},
        {
            "$set": {"rol": "ADMIN", "activo": True},
            "$setOnInsert": {"nombre": "Administrador", "fake": False, "creadoEn": datetime.now(UTC), "creadoPor": "sistema"},
        },
        upsert=True,
    )


async def seed_dev_users(database) -> int:
    n = 0
    for email, nombre, rol in DEV_USERS:
        res = await database.allowed_users.update_one(
            {"email": email},
            {
                "$set": {"nombre": nombre, "rol": rol, "activo": True, "fake": True},
                "$setOnInsert": {"creadoEn": datetime.now(UTC), "creadoPor": "seed"},
            },
            upsert=True,
        )
        n += 1 if res.upserted_id else 0
    return n
