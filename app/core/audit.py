from datetime import UTC, datetime
from typing import Any

from .db import db


async def audit(user_email: str, accion: str, entidad: str, entidad_id: Any = None, detalle: dict | None = None) -> None:
    await db().audit_log.insert_one(
        {
            "en": datetime.now(UTC),
            "usuario": user_email,
            "accion": accion,
            "entidad": entidad,
            "entidadId": str(entidad_id) if entidad_id is not None else None,
            "detalle": detalle or {},
        }
    )
