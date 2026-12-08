from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator
from pymongo.errors import DuplicateKeyError

from app.api.common import jsonable, oid
from app.core.audit import audit
from app.core.config import get_settings
from app.core.db import db
from app.core.roles import Role
from app.core.security import CurrentUser, require_roles

router = APIRouter(prefix="/api/users", tags=["usuarios"])
Admin = Annotated[CurrentUser, Depends(require_roles(Role.ADMIN))]


class UserIn(BaseModel):
    email: str
    nombre: str = ""
    rol: Role
    activo: bool = True

    @field_validator("email")
    @classmethod
    def _domain(cls, v: str) -> str:
        v = v.strip().lower()
        dom = get_settings().allowed_domain
        if not v.endswith("@" + dom):
            raise ValueError(f"El correo debe ser @{dom}")
        return v


class UserPatch(BaseModel):
    nombre: str | None = None
    rol: Role | None = None
    activo: bool | None = None


@router.get("")
async def list_users(_: Admin):
    return jsonable(await db().allowed_users.find().sort("email").to_list(None))


@router.post("", status_code=201)
async def create_user(body: UserIn, admin: Admin):
    doc = {**body.model_dump(), "rol": body.rol.value, "creadoEn": datetime.now(UTC), "creadoPor": admin.email, "fake": False}
    try:
        res = await db().allowed_users.insert_one(doc)
    except DuplicateKeyError:
        raise HTTPException(409, "El correo ya existe en la lista")
    await audit(admin.email, "crear_usuario", "allowed_users", res.inserted_id, {"email": body.email, "rol": body.rol})
    return jsonable({**doc, "_id": res.inserted_id})


@router.patch("/{user_id}")
async def update_user(user_id: str, body: UserPatch, admin: Admin):
    u = await db().allowed_users.find_one({"_id": oid(user_id)})
    if not u:
        raise HTTPException(404, "Usuario no encontrado")
    changes = {k: (v.value if isinstance(v, Role) else v) for k, v in body.model_dump().items() if v is not None}
    if u["email"] == get_settings().admin_email and (changes.get("activo") is False or changes.get("rol", "ADMIN") != "ADMIN"):
        raise HTTPException(400, "No se puede desactivar ni cambiar el rol del administrador principal")
    await db().allowed_users.update_one({"_id": u["_id"]}, {"$set": changes})
    await audit(admin.email, "editar_usuario", "allowed_users", u["_id"], changes)
    return jsonable(await db().allowed_users.find_one({"_id": u["_id"]}))


@router.delete("/{user_id}", status_code=204)
async def delete_user(user_id: str, admin: Admin):
    u = await db().allowed_users.find_one({"_id": oid(user_id)})
    if not u:
        raise HTTPException(404, "Usuario no encontrado")
    if u["email"] == get_settings().admin_email:
        raise HTTPException(400, "No se puede eliminar al administrador principal")
    await db().allowed_users.delete_one({"_id": u["_id"]})
    await audit(admin.email, "eliminar_usuario", "allowed_users", u["_id"], {"email": u["email"]})
