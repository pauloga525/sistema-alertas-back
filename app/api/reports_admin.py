import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response

from app.api.alerts import alert_filter, course_codes
from app.api.common import jsonable, oid
from app.core.audit import audit
from app.core.config import get_settings
from app.core.db import db
from app.core.roles import Role
from app.core.security import CurrentUser, require_roles
from app.domain.phase_rules import default_rules
from app.services import reports
from app.services.importer import import_students
from app.services.rules_service import get_params, get_rules, reset_rules, set_params, set_rules
from app.services.school_years import AnioAbiertoQ, AnioQ

router = APIRouter(prefix="/api", tags=["reportes", "admin"])
Reader = Annotated[CurrentUser, Depends(require_roles(*Role))]
Admin = Annotated[CurrentUser, Depends(require_roles(Role.ADMIN))]
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/reports/dashboard")
async def dashboard(_: Reader, anio: AnioQ):
    return await reports.dashboard(anio, await get_params(anio))


@router.get("/reports/riesgo-multiple")
async def riesgo_multiple(_: Reader, anio: AnioQ):
    p = await get_params(anio)
    return await reports.multi_subject_risk(anio, float(p["umbral"]))


@router.get("/reports/alerts.xlsx")
async def alerts_xlsx(
    user: Reader, anio: AnioQ, fase: int | None = None, curso: str | None = None, asignatura: str | None = None, estado: str | None = None, q: str | None = None,
    nivel: str | None = None, grado: str | None = None,
):
    f = alert_filter(fase, curso, asignatura, estado, q, anio=anio, cursos=await course_codes(nivel, grado, anio))
    data = await reports.alerts_excel(f, await get_params(anio))
    await audit(user.email, "exportar_excel", "alerts", detalle={"anioLectivo": anio})
    name = f"matriz_alerta_temprana_{anio}_{datetime.now(UTC):%Y%m%d}.xlsx"
    return Response(data, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/reports/student/{student_id}.pdf")
async def student_pdf(student_id: str, user: Reader):
    sid = oid(student_id)
    st = await db().students.find_one({"_id": sid}, {"anioLectivo": 1})
    if not st:
        raise HTTPException(404, "Alumno no encontrado")
    data = await reports.student_pdf(sid, await get_params(st["anioLectivo"]))
    await audit(user.email, "reporte_alumno_pdf", "students", student_id)
    return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="alumno_{student_id}.pdf"'})


# ---------- Administración ----------


@router.get("/admin/rules")
async def rules(_: Reader):
    return await get_rules()


@router.put("/admin/rules")
async def put_rules(body: dict, admin: Admin):
    for tipo in ("ANUAL", "MEDIO_ANIO"):
        if tipo not in body:
            raise HTTPException(400, f"Falta {tipo}")
        for fase, items in body[tipo].items():
            for it in items:
                if not {"key", "actor", "descripcion"} <= set(it):
                    raise HTTPException(400, f"Ítem incompleto en {tipo} fase {fase}")
                it.setdefault("anexo", "")
                it.setdefault("obligatorio", True)
    await set_rules(body)
    await audit(admin.email, "editar_checklist", "settings")
    return {"ok": True, "nota": "Aplica a fases que se alcancen desde ahora; las fases ya creadas conservan su checklist."}


@router.post("/admin/rules/reset")
async def rules_reset(admin: Admin):
    await reset_rules()
    await audit(admin.email, "restablecer_checklist", "settings")
    return default_rules()


@router.get("/admin/params")
async def params(_: Reader):
    return await get_params()


@router.put("/admin/params")
async def put_params(body: dict, admin: Admin):
    res = await set_params(body)
    await audit(admin.email, "editar_parametros", "settings", detalle=res)
    return res


@router.get("/admin/audit")
async def audit_log(_: Admin, limit: int = 200, usuario: str | None = None):
    f = {"usuario": usuario} if usuario else {}
    return jsonable(await db().audit_log.find(f).sort("en", -1).limit(min(limit, 1000)).to_list(None))


@router.post("/admin/import-students")
async def import_xlsx(admin: Admin, anio: AnioAbiertoQ, archivo: UploadFile = File(...), marcarRetirados: bool = Form(False)):
    if not (archivo.filename or "").lower().endswith(".xlsx"):
        raise HTTPException(400, "Debe ser un archivo .xlsx")
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
        tmp.write(await archivo.read())
        path = Path(tmp.name)
    try:
        res = await import_students(db(), path, anio, marcar_retirados=marcarRetirados)
    except KeyError as e:
        raise HTTPException(422, f"Columna faltante en el Excel: {e}")
    finally:
        path.unlink(missing_ok=True)
    await audit(admin.email, "importar_alumnos", "students", detalle={**res, "anioLectivo": anio})
    return res


# ---------- Solo pruebas: restaurar la base borrando todas las notas cargadas ----------
# Colecciones que nacen de las cargas de notas. NO se tocan alumnos, asignaturas, usuarios,
# checklist/parámetros, modelo de evidencias ni la auditoría.
COLECCIONES_DE_NOTAS = ("grades", "grade_versions", "grade_uploads", "grade_upload_rows", "low_insumos", "alerts", "fs.files", "fs.chunks")
FRASE_RESTORE = "BORRAR"


def register_test_restore(r: APIRouter) -> None:
    """Solo se registra con APP_ENV=dev (base de pruebas): en producción el endpoint no existe."""

    @r.post("/admin/test/restore")
    async def restore_test_db(user: Admin, body: dict):
        s = get_settings()
        if not s.is_dev or s.db_name == "sat_produccion":  # doble candado
            raise HTTPException(403, "Solo disponible en la base de pruebas")
        if (body or {}).get("confirmar") != FRASE_RESTORE:
            raise HTTPException(400, f"Escriba {FRASE_RESTORE} para confirmar")
        borrados = {}
        for c in COLECCIONES_DE_NOTAS:
            borrados[c] = (await db()[c].delete_many({})).deleted_count
        await audit(user.email, "restaurar_base_pruebas", "database", s.db_name, borrados)
        return {"baseDatos": s.db_name, "borrados": borrados}


if get_settings().is_dev:
    register_test_restore(router)
