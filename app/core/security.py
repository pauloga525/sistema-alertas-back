from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import get_settings
from .db import db
from .roles import Role

bearer = HTTPBearer(auto_error=False)


def create_token(email: str, role: str, nombre: str) -> str:
    s = get_settings()
    now = datetime.now(UTC)
    payload = {
        "sub": email,
        "role": role,
        "name": nombre,
        "env": s.app_env,
        "iat": now,
        "exp": now + timedelta(minutes=s.jwt_expire_minutes),
    }
    return jwt.encode(payload, s.jwt_secret, algorithm="HS256")


class CurrentUser(dict):
    @property
    def email(self) -> str:
        return self["email"]

    @property
    def role(self) -> Role:
        return Role(self["rol"])


async def get_current_user(
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> CurrentUser:
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "No autenticado")
    s = get_settings()
    try:
        payload = jwt.decode(creds.credentials, s.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Token inválido o expirado")
    if payload.get("env") != s.app_env:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Token de otro entorno")
    # Se revalida contra la lista blanca en cada request: si el admin lo desactiva, pierde acceso inmediato.
    user = await db().allowed_users.find_one({"email": payload["sub"], "activo": True}, {"_id": 0})
    if not user:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Usuario no autorizado")
    return CurrentUser(user)


def require_roles(*roles: Role):
    allowed = set(roles)

    async def dep(user: Annotated[CurrentUser, Depends(get_current_user)]) -> CurrentUser:
        if user.role not in allowed:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Su rol no tiene permiso para esta acción")
        return user

    return dep


AnyUser = Annotated[CurrentUser, Depends(get_current_user)]
