"""En PROD ninguna ruta responde sin sesión, salvo /api/health y el login con Google."""

import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = r"""
import json, re
from fastapi.testclient import TestClient
from app.main import app

c = TestClient(app)  # sin "with": no corre el arranque (no toca la base)


def rutas(routes, prefijo=""):
    # FastAPI reciente guarda los routers incluidos como objetos propios: se recorren también.
    for r in routes:
        if hasattr(r, "path"):
            r.full = prefijo + r.path
            yield r
        elif hasattr(r, "original_router"):
            yield from rutas(r.original_router.routes, prefijo + (r.include_context.prefix or ""))


res = {}
for r in rutas(app.routes):
    for m in sorted(getattr(r, "methods", None) or []):
        if m in ("HEAD", "OPTIONS"):
            continue
        path = re.sub(r"\{[^}]+\}", "000000000000000000000000", r.full)
        res[f"{m} {r.full}"] = c.request(m, path).status_code
print(json.dumps(res))
"""


def test_en_prod_todo_exige_sesion():
    env = {**os.environ, "APP_ENV": "prod", "JWT_SECRET": "x" * 64, "GOOGLE_CLIENT_ID": "prueba.apps.googleusercontent.com",
           "MONGO_DB": "sat_test_prod"}
    out = subprocess.run([sys.executable, "-c", SCRIPT], cwd=Path(__file__).parents[1], env=env,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout.strip().splitlines()[-1])
    assert len(res) > 40, res  # se recorrieron todas las rutas de los routers
    assert res.pop("GET /api/health") == 200
    assert res.pop("POST /api/auth/google") in (401, 422)  # sin credencial válida no entra
    assert "POST /api/auth/dev-login" not in res and "GET /api/docs" not in res
    abiertas = {k: v for k, v in res.items() if v != 401}
    assert not abiertas, f"Rutas accesibles sin sesión en PROD: {abiertas}"


def test_health_no_revela_datos():
    from fastapi.testclient import TestClient
    from app.main import app
    assert TestClient(app).get("/api/health").json() == {"ok": True}
