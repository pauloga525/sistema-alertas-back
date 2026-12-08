import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import alerts, auth, comparisons, evidence, reports_admin, school_years, uploads, users
from app.core.config import get_settings
from app.core.db import close, db, ensure_indexes
from app.services.alerts_service import recompute
from app.services.bootstrap import ensure_admin
from app.services.school_years import ensure_school_years, esta_cerrado
from app.services.subjects_service import unify_subjects

settings = get_settings()
logging.basicConfig(level=logging.INFO)
log = logging.getLogger("sat")
log.setLevel(logging.DEBUG if settings.is_dev else logging.INFO)  # no DEBUG global: pymongo registraría cada consulta


@asynccontextmanager
async def lifespan(_: FastAPI):
    await ensure_indexes()
    await ensure_admin(db())
    await ensure_school_years(db())

    async def recompute_abiertos(sid, subj, anio):  # los años cerrados no se recalculan: quedan congelados
        if not await esta_cerrado(anio):
            await recompute(sid, subj, anio)

    rep = await unify_subjects(db(), recompute_fn=recompute_abiertos)  # idempotente: fusiona asignaturas con nombres equivalentes
    if rep["fusionadas"]:
        log.info("Asignaturas unificadas al arrancar: %d grupos", len(rep["fusionadas"]))
    log.info("SAT iniciado: entorno=%s base=%s", settings.app_env, settings.db_name)
    yield
    await close()


app = FastAPI(
    title="Sistema de Alerta Temprana de Bajos Resultados — UETS",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/api/docs" if settings.is_dev else None,
    redoc_url=None,
    openapi_url="/api/openapi.json" if settings.is_dev else None,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_list,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.middleware("http")
async def security_headers(request, call_next):
    resp = await call_next(request)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return resp


for r in (auth.router, users.router, school_years.router, uploads.router, alerts.router, comparisons.router, evidence.router, reports_admin.router):
    app.include_router(r)


@app.get("/api/health")
async def health():
    """Único endpoint público en producción (además del login): solo indica que el servidor está en línea."""
    return {"ok": True}
