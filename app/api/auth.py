from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from pydantic import BaseModel

from app.core.audit import audit
from app.core.config import get_settings
from app.services.school_years import vigente
from app.core.db import db
from app.core.security import AnyUser, create_token

router = APIRouter(prefix="/api/auth", tags=["auth"])


class GoogleLogin(BaseModel):
    credential: str


class DevLogin(BaseModel):
    email: str


async def _login(email: str, via: str, nombre_google: str = "") -> dict:
    email = email.strip().lower()
    s = get_settings()
    if not email.endswith("@" + s.allowed_domain):
        raise HTTPException(403, f"Solo se permiten cuentas @{s.allowed_domain}")
    user = await db().allowed_users.find_one({"email": email, "activo": True})
    if not user:
        await audit(email, "login_rechazado", "auth", detalle={"via": via, "motivo": "no está en la lista blanca"})
        raise HTTPException(403, "Su correo no está en la lista de usuarios permitidos. Contacte al administrador.")
    upd: dict = {"ultimoAcceso": datetime.now(UTC)}
    if nombre_google and not user.get("nombre"):
        upd["nombre"] = user["nombre"] = nombre_google  # el admin puede dar de alta solo el correo
    await db().allowed_users.update_one({"_id": user["_id"]}, {"$set": upd})
    await audit(email, "login", "auth", detalle={"via": via})
    return {
        "token": create_token(email, user["rol"], user.get("nombre", "")),
        "user": {"email": email, "nombre": user.get("nombre", ""), "rol": user["rol"]},
    }


async def _config() -> dict:
    s = get_settings()
    cfg = {"env": s.app_env, "googleClientId": s.google_client_id, "dominio": s.allowed_domain, "anioLectivo": (await vigente())["codigo"], "baseDatos": s.db_name}
    if s.is_dev:
        users = await db().allowed_users.find({"activo": True, "fake": True}, {"_id": 0, "email": 1, "nombre": 1, "rol": 1}).to_list(None)
        cfg["devUsers"] = users
    return cfg


if get_settings().is_dev:
    # DEV: público, la pantalla de login lo necesita para listar los usuarios fake.
    @router.get("/config")
    async def auth_config():
        return await _config()
else:
    # PROD: solo con sesión iniciada. El login toma el ID de Google de env.js del frontend.
    @router.get("/config")
    async def auth_config_prod(_: AnyUser):
        return await _config()


@router.post("/google")
async def google_login(body: GoogleLogin):
    s = get_settings()
    if not s.google_client_id:
        raise HTTPException(503, "Login con Google no configurado (GOOGLE_CLIENT_ID)")
    try:
        # Verifica firma, audiencia (client id), emisor y expiración. Descarga los certificados de Google
        # (HTTP síncrono), por eso corre en un hilo para no bloquear el servidor.
        info = await run_in_threadpool(
            id_token.verify_oauth2_token, body.credential, google_requests.Request(), s.google_client_id, 10  # 10 s de tolerancia de reloj
        )
    except ValueError:
        raise HTTPException(401, "Token de Google inválido o expirado")
    if info.get("hd") != s.allowed_domain or not info.get("email_verified"):
        raise HTTPException(403, f"Solo se permiten cuentas institucionales @{s.allowed_domain}")
    return await _login(info["email"], "google", nombre_google=info.get("name", ""))


def register_dev_login(r: APIRouter) -> None:
    """Solo se registra cuando APP_ENV=dev: en prod este endpoint no existe."""

    @r.post("/dev-login")
    async def dev_login(body: DevLogin):
        user = await db().allowed_users.find_one({"email": body.email.strip().lower(), "fake": True})
        if not user:
            raise HTTPException(403, "Solo usuarios fake de desarrollo")
        return await _login(body.email, "dev")


@router.get("/me")
async def me(user: AnyUser):
    return {"email": user.email, "nombre": user.get("nombre", ""), "rol": user["rol"]}


if get_settings().is_dev:
    register_dev_login(router)
