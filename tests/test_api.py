"""Prueba de integración de punta a punta contra una base temporal `sat_test` (Mongo local)."""

import os

os.environ["APP_ENV"] = "dev"
os.environ["MONGO_DB"] = "sat_test"

from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from pymongo import MongoClient  # noqa: E402
from bson import ObjectId  # noqa: E402

from app.core.config import get_settings  # noqa: E402

get_settings.cache_clear()

from app.main import app  # noqa: E402
from app.services.importer import parse_curso  # noqa: E402

FIX = Path(__file__).parent / "fixtures" / "plantilla_10A_aporte1.pdf"
ANIO = get_settings().academic_year


@pytest.fixture(scope="module")
def client():
    sync = MongoClient()
    sync.drop_database("sat_test")
    d = sync["sat_test"]
    curso = parse_curso("EDUCACIÓN GENERAL BÁSICA Básica Superior 10 A")
    for i, (ap, nom) in enumerate([("ABAD MESA", "XAVIER EMILIO"), ("NUÑEZ FARIAS", "DANIEL FERNANDO"), ("PONCE HIDALGO", "MARCELO SEBASTIAN")]):
        d.students.insert_one({
            "alumnoId": 9000 + i, "anioLectivo": ANIO, "nombres": nom, "apellidos": ap,
            "nombreCompleto": f"{ap}, {nom}", "nombreNormalizado": f"{ap}, {nom}".replace("Ñ", "N"),
            "curso": curso, "representantes": [],
        })
    for email, rol in [("admin.dev@uets.edu.ec", "ADMIN"), ("rector.dev@uets.edu.ec", "RECTORADO"), ("dece.dev@uets.edu.ec", "DECE")]:
        d.allowed_users.insert_one({"email": email, "rol": rol, "activo": True, "fake": True, "nombre": rol})
    with TestClient(app) as c:
        yield c
    sync.drop_database("sat_test")


def login(c, email):
    r = c.post("/api/auth/dev-login", json={"email": email})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_auth_rules(client):
    assert client.get("/api/alerts").status_code == 401
    assert client.post("/api/auth/dev-login", json={"email": "otro@gmail.com"}).status_code == 403
    # el admin real existe pero no es fake -> no puede entrar por dev-login
    assert client.post("/api/auth/dev-login", json={"email": "pauloga@uets.edu.ec"}).status_code == 403
    cfg = client.get("/api/auth/config").json()
    assert cfg["env"] == "dev" and len(cfg["devUsers"]) == 3


def test_flujo_completo(client):
    dece = login(client, "dece.dev@uets.edu.ec")
    rector = login(client, "rector.dev@uets.edu.ec")
    admin = login(client, "admin.dev@uets.edu.ec")

    # Rectorado es solo lectura
    with FIX.open("rb") as f:
        assert client.post("/api/uploads", headers=rector, files={"archivo": ("n.pdf", f, "application/pdf")}).status_code == 403
    with FIX.open("rb") as f:
        r = client.post("/api/uploads", headers=dece, files={"archivo": ("n.pdf", f, "application/pdf")})
    assert r.status_code == 201, r.text
    up = r.json()
    assert up["resumen"]["emparejados"] == 3 and up["aporte"] == 1 and up["resumen"]["hojas"] == 1
    assert "filas" not in up  # las filas se piden paginadas
    todas = client.get(f"/api/uploads/{up['id']}/filas?vista=todas", headers=dece).json()
    assert todas["total"] == 14 and all(f["hoja"] == 0 for f in todas["items"])
    bajos = client.get(f"/api/uploads/{up['id']}/filas?vista=bajos", headers=dece).json()
    assert [f["alumnoPdf"] for f in bajos["items"]] == ["NUÑEZ FARIAS, DANIEL FERNANDO"]
    atencion = client.get(f"/api/uploads/{up['id']}/filas", headers=dece).json()
    assert atencion["total"] == 11  # las 11 filas sin alumno en la base de prueba
    assert up["resumen"]["reemplazan"] == 0 and up["resumen"]["otroParalelo"] == 0
    assert client.get(f"/api/uploads/{up['id']}/filas?vista=todas&excluir=0", headers=dece).json()["total"] == 0

    r = client.post(f"/api/uploads/{up['id']}/confirm", headers=dece, json={"aporte": 1})
    assert r.status_code == 200, r.text
    res = r.json()
    assert (res["guardados"], res["omitidos"], res["alumnosConAlerta"], res["asignaturas"]) == (3, 11, 1, 1)

    alerts = client.get("/api/alerts", headers=rector).json()
    assert alerts["total"] == 1
    a = alerts["items"][0]
    assert a["alumno"].startswith("NUÑEZ") and a["fase"] == 1 and a["estado"] == "PENDIENTE"

    # Confirmar el ítem de fase 1 con adjunto -> fase completa
    r = client.post(
        f"/api/alerts/{a['id']}/fases/1/items/incidencia",
        headers=dece,
        data={"estado": "CUMPLIDA", "observacion": "Registrada en Esemtia", "fechaEjecucion": "2026-11-10"},
        files={"archivo": ("anexo20.pdf", b"%PDF-1.4 x", "application/pdf")},
    )
    assert r.status_code == 200, r.text
    det = r.json()
    assert det["fases"]["1"]["completa"] and det["estado"] == "AL_DIA"
    fid = det["fases"]["1"]["items"][0]["adjuntos"][0]["fileId"]
    assert client.get(f"/api/files/{fid}", headers=rector).status_code == 200

    # Volver a analizar la fase: el docente se equivocó al reportarla como cumplida
    url = f"/api/alerts/{a['id']}/fases/1/reabrir"
    assert client.post(url, headers=rector, json={"motivo": "Se reportó por error"}).status_code == 403
    assert client.post(url, headers=dece, json={"motivo": "x"}).status_code == 400
    assert client.post(f"/api/alerts/{a['id']}/fases/9/reabrir", headers=dece, json={"motivo": "Error docente"}).status_code == 404
    r = client.post(url, headers=dece, json={"motivo": "El docente no registró la incidencia"})
    assert r.status_code == 200, r.text
    det = r.json()
    it = det["fases"]["1"]["items"][0]
    assert it["estado"] == "PENDIENTE" and it["confirmadoPor"] is None and it["adjuntos"] == []
    assert it["historial"][0]["estado"] == "CUMPLIDA" and it["historial"][0]["adjuntos"][0]["fileId"] == fid
    assert det["fases"]["1"]["reaperturas"][0]["items"] == ["incidencia"]
    assert not det["fases"]["1"]["completa"] and det["estado"] == "PENDIENTE"
    # sin acciones confirmadas no hay nada que reabrir
    assert client.post(url, headers=dece, json={"motivo": "Otra vez"}).status_code == 400

    # Evidencia: "esfero negro" -> modelo dice no válido; DECE decide No -> fase vuelve a 0
    lows = client.get("/api/evidence", headers=dece).json()
    assert lows["total"] == 1
    low = lows["items"][0]
    pred = client.post(f"/api/evidence/{low['id']}/analyze", headers=dece, json={"texto": "Se le puso 5 por usar esfero negro en lugar de azul"}).json()
    assert pred["valido"] is False
    r = client.post(f"/api/evidence/{low['id']}/decision", headers=dece, json={"valido": False})
    assert r.json()["faseActual"] == 0 and r.json()["coincideConModelo"] is True
    # La asignatura sigue en la lista (sin fase) para poder corregir la decisión
    lst = client.get("/api/alerts", headers=rector).json()
    assert lst["total"] == 1 and lst["items"][0]["fase"] == 0 and lst["items"][0]["excluidos"] == 1
    assert client.get("/api/alerts", headers=rector, params={"fase": 1}).json()["total"] == 0
    # Corregir la decisión exige motivo y guarda la anterior en el historial
    dec_url = f"/api/evidence/{low['id']}/decision"
    assert client.post(dec_url, headers=dece, json={"valido": True}).status_code == 400
    r = client.post(dec_url, headers=dece, json={"valido": True, "comentario": "Se marcó por error"})
    assert r.status_code == 200 and r.json()["faseActual"] == 1
    det = client.get(f"/api/alerts/{a['id']}", headers=dece).json()
    li = det["insumosBajos"][0]
    assert li["cuentaParaFase"] and li["historialDecisiones"][0]["valido"] is False
    assert li["historialDecisiones"][0]["motivo"] == "Se marcó por error"
    # El checklist de la fase 1 se conserva al volver la fase
    assert det["fase"] == 1 and det["fases"]["1"]["vigente"]
    r = client.post(dec_url, headers=dece, json={"valido": False, "comentario": "Ahora sí: esfero negro"})
    assert r.json()["faseActual"] == 0

    # Reportes
    assert client.get("/api/reports/dashboard", headers=rector).status_code == 200
    assert client.get("/api/reports/alerts.xlsx", headers=rector).content[:2] == b"PK"
    st = client.get("/api/students", headers=rector, params={"q": "NUÑEZ"}).json()["items"][0]
    assert client.get(f"/api/reports/student/{st['id']}.pdf", headers=rector).content[:4] == b"%PDF"

    # Gestión de usuarios: solo admin, solo dominio institucional
    assert client.post("/api/users", headers=dece, json={"email": "x@uets.edu.ec", "rol": "DPEI"}).status_code == 403
    assert client.post("/api/users", headers=admin, json={"email": "x@gmail.com", "rol": "DPEI"}).status_code == 422
    assert client.post("/api/users", headers=admin, json={"email": "nuevo@uets.edu.ec", "rol": "DPEI"}).status_code == 201
    # auditoría registrada
    assert len(client.get("/api/admin/audit", headers=admin).json()) > 5


def test_login_google(client, monkeypatch):
    """Flujo /api/auth/google con la verificación de Google simulada (no se llama a Google)."""
    from google.oauth2 import id_token

    s = get_settings()
    monkeypatch.setattr(s, "google_client_id", "test-client.apps.googleusercontent.com")
    tokens = {
        "ok": {"email": "Docente.Nuevo@uets.edu.ec", "hd": "uets.edu.ec", "email_verified": True, "name": "Docente Nuevo"},
        "otro-dominio": {"email": "x@gmail.com", "email_verified": True},
        "no-verificado": {"email": "dece.dev@uets.edu.ec", "hd": "uets.edu.ec", "email_verified": False},
        "no-en-lista": {"email": "intruso@uets.edu.ec", "hd": "uets.edu.ec", "email_verified": True},
    }

    def fake_verify(cred, request, audience, clock_skew_in_seconds=0):
        assert audience == "test-client.apps.googleusercontent.com"
        if cred not in tokens:
            raise ValueError("firma inválida")
        return tokens[cred]

    monkeypatch.setattr(id_token, "verify_oauth2_token", fake_verify)
    MongoClient()["sat_test"].allowed_users.insert_one(
        {"email": "docente.nuevo@uets.edu.ec", "rol": "DECE", "activo": True, "nombre": ""}
    )
    post = lambda c: client.post("/api/auth/google", json={"credential": c})  # noqa: E731

    assert post("basura").status_code == 401
    assert post("otro-dominio").status_code == 403
    assert post("no-verificado").status_code == 403
    r = post("no-en-lista")
    assert r.status_code == 403 and "lista" in r.json()["detail"]
    r = post("ok")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["user"] == {"email": "docente.nuevo@uets.edu.ec", "nombre": "Docente Nuevo", "rol": "DECE"}
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {body['token']}"})
    assert me.status_code == 200 and me.json()["rol"] == "DECE"
    # desactivado por el admin -> el token deja de servir y no puede volver a entrar
    MongoClient()["sat_test"].allowed_users.update_one({"email": "docente.nuevo@uets.edu.ec"}, {"$set": {"activo": False}})
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {body['token']}"}).status_code in (401, 403)
    assert post("ok").status_code == 403


def test_asignaturas_con_nombres_equivalentes_se_unifican(client, tmp_path):
    """Dos aportes con la asignatura escrita distinto cuentan como UNA asignatura (fases acumuladas)."""
    from scripts.make_sample_pdf import build

    dece = login(client, "dece.dev@uets.edu.ec")
    rows = [("NUÑEZ FARIAS, DANIEL FERNANDO", 6, [5, 8])]
    for aporte, nombre in ((1, ("Mod. Soldadura",)), (2, ("MOD SOLDADURA",))):
        pdf = tmp_path / f"a{aporte}.pdf"
        build(str(pdf), rows, aporte=aporte, asignatura=nombre)
        up = client.post("/api/uploads", headers=dece, files={"archivo": (pdf.name, pdf.open("rb"), "application/pdf")}).json()
        r = client.post(f"/api/uploads/{up['id']}/confirm", headers=dece, json={"aporte": aporte})
        assert r.status_code == 200, r.text
    d = MongoClient()["sat_test"]
    subs = list(d.subjects.find({"nombreNormalizado": "MOD SOLDADURA"}))
    assert len(subs) == 1
    alert = d.alerts.find_one({"subjectId": subs[0]["_id"]})
    assert alert["fase"] == 2  # un insumo < 7 en cada aporte


def test_unify_subjects_fusiona_existentes():
    import asyncio
    from datetime import UTC, datetime

    from bson import ObjectId
    from pymongo import AsyncMongoClient

    from app.services.subjects_service import unify_subjects

    async def run():
        c = AsyncMongoClient(tz_aware=True)
        d = c["sat_test_unify"]
        await c.drop_database("sat_test_unify")
        await d.grades.create_index([("studentId", 1), ("subjectId", 1), ("anioLectivo", 1), ("aporte", 1)], unique=True)
        await d.alerts.create_index([("studentId", 1), ("subjectId", 1), ("anioLectivo", 1)], unique=True)
        a, b, st = ObjectId(), ObjectId(), ObjectId()
        now = datetime.now(UTC)
        await d.subjects.insert_many([
            {"_id": a, "nombre": "MOD.DIBUJO TECNICO APLICADO", "nombreNormalizado": "MOD.DIBUJO TECNICO APLICADO", "creadoEn": now},
            {"_id": b, "nombre": "MOD. DIBUJO TÉCNICO APLICADO", "nombreNormalizado": "MOD. DIBUJO TECNICO APLICADO", "creadoEn": now},
        ])
        await d.grades.insert_many([
            {"studentId": st, "subjectId": a, "anioLectivo": "X", "aporte": 1, "actualizadoEn": now},
            {"studentId": st, "subjectId": b, "anioLectivo": "X", "aporte": 2, "actualizadoEn": now},
            {"studentId": ObjectId(), "subjectId": b, "anioLectivo": "X", "aporte": 1, "actualizadoEn": now},
        ])
        await d.alerts.insert_one({"studentId": st, "subjectId": a, "anioLectivo": "X", "fases": []})
        calls = []

        async def rc(sid, subj, anio):
            calls.append((sid, subj, anio))

        r = await unify_subjects(d, recompute_fn=rc)
        subs = await d.subjects.find().to_list(None)
        out = (r, subs, await d.grades.distinct("subjectId"), await d.alerts.distinct("subjectId"), calls)
        again = await unify_subjects(d, recompute_fn=rc)
        await c.drop_database("sat_test_unify")
        await c.close()
        return out, again

    (r, subs, g_subj, a_subj, calls), again = asyncio.run(run())
    assert len(subs) == 1 and subs[0]["_id"] == g_subj[0] == a_subj[0] and len(g_subj) == 1
    assert subs[0]["nombre"] == "MOD. DIBUJO TÉCNICO APLICADO"  # queda la que tenía más notas
    assert subs[0]["nombreNormalizado"] == "MOD DIBUJO TECNICO APLICADO"
    assert r["fusionadas"][0]["notasMovidas"] == 1 and calls
    assert again["fusionadas"] == [] and again["clavesActualizadas"] == 0


def test_aportes_versiones_y_comparaciones(client, tmp_path):
    """Aporte 2 sin aporte 1 avisa; re-subir un aporte guarda la versión anterior; evolución y comparativo."""
    from scripts.make_sample_pdf import build

    dece = login(client, "dece.dev@uets.edu.ec")

    def subir(aporte, rows, nombre="pdf"):
        pdf = tmp_path / f"{nombre}.pdf"
        build(str(pdf), rows, aporte=aporte, asignatura=("FISICA COMPARADA",))
        up = client.post("/api/uploads", headers=dece, files={"archivo": (pdf.name, pdf.open("rb"), "application/pdf")}).json()
        r = client.post(f"/api/uploads/{up['id']}/confirm", headers=dece, json={"aporte": aporte})
        assert r.status_code == 200, r.text
        return up, r.json()

    arpi = "ABAD MESA, XAVIER EMILIO"
    # Asignatura nueva en aporte 2: al confirmar avisa que falta el aporte 1
    up2, res = subir(2, [(arpi, 8, [8, 9])], "a2")
    assert any("aporte 1" in a for a in res["avisos"])
    _, res = subir(1, [(arpi, 6, [5, 8])], "a1")
    assert res["reemplazadas"] == 0
    # El aporte 3 ya no avisa en la previsualización porque el 2 existe
    up3, _ = subir(3, [(arpi, 5, [4, 6])], "a3")
    assert up3["aportesFaltantes"] == []
    # Re-subir el aporte 2 con otra nota: reemplaza y guarda la versión anterior
    up2b, res = subir(2, [(arpi, 9, [9, 9])], "a2b")
    assert (res["reemplazadas"], res["cambiadas"]) == (1, 1)

    st = client.get("/api/students", headers=dece, params={"q": "ABAD"}).json()["items"][0]
    vers = client.get(f"/api/students/{st['id']}/versiones", headers=dece).json()
    assert len(vers) == 1 and vers[0]["anterior"]["nota"] == 8 and vers[0]["nuevo"]["nota"] == 9 and vers[0]["reemplazadoPor"] == "dece.dev@uets.edu.ec"

    ev = client.get(f"/api/students/{st['id']}/evolucion", headers=dece).json()
    asig = next(a for a in ev["asignaturas"] if a["asignatura"] == "FISICA COMPARADA")
    ap = {a["aporte"]: a for a in asig["aportes"]}
    assert (ap[1]["nota"], ap[2]["nota"], ap[3]["nota"]) == (6, 9, 5)
    assert ap[2]["tendencia"] == "mejora" and ap[3]["tendencia"] == "empeora" and ap[2]["versiones"] == 1
    assert ap[1]["fase"] == 1 and ap[3]["fase"] == 3  # 5 en A1; 4 y 6 en A3
    t = {x["trimestre"]: x for x in asig["trimestres"]}
    assert t[1]["promedioAportes"] == 7.5 and t[2]["promedioAportes"] == 5.0
    assert ev["notaTrimestralPendiente"] is True and len(ev["anios"]) == 1 and ev["anios"][0]["actual"]

    comp = client.get("/api/reports/comparativo", headers=dece, params={"curso": "10 A"}).json()
    fila = next(a for a in comp["asignaturas"] if a["asignatura"] == "FISICA COMPARADA")
    assert fila["aportes"]["1"]["promedio"] == 6 and fila["aportes"]["1"]["bajoUmbral"] == 1
    assert fila["aportes"]["2"]["tendencia"] == "mejora"
    assert fila["trimestres"]["1"]["promedio"] == 7.5 and fila["trimestres"]["1"]["alumnos"] == 1
    assert comp["alumnos"] == 3 and 1 in comp["aportesCargados"]
    assert client.get("/api/reports/comparativo", headers=dece, params={"nivel": "SUP", "grado": "10"}).status_code == 200

    # Eliminar PDF guardado: solo admin; primero el más reciente; restaura la versión anterior
    admin = login(client, "admin.dev@uets.edu.ec")
    nota_a2 = lambda: next(  # noqa: E731
        (a.get("nota") for a in next(x for x in client.get(f"/api/students/{st['id']}/evolucion", headers=dece).json()["asignaturas"]
                                 if x["asignatura"] == "FISICA COMPARADA")["aportes"] if a["aporte"] == 2), None)
    assert client.delete(f"/api/uploads/{up2b['id']}/guardada", headers=dece).status_code == 403
    r = client.delete(f"/api/uploads/{up2['id']}/guardada", headers=admin)
    assert r.status_code == 409 and "a2b.pdf" in r.json()["detail"]
    r = client.delete(f"/api/uploads/{up2b['id']}/guardada", headers=admin)
    assert r.status_code == 200 and r.json()["restauradas"] == 1
    assert nota_a2() == 8 and client.get(f"/api/students/{st['id']}/versiones", headers=dece).json() == []
    r = client.delete(f"/api/uploads/{up2['id']}/guardada", headers=admin)
    assert r.status_code == 200 and r.json()["eliminadas"] == 1
    assert nota_a2() is None
    assert client.get(f"/api/uploads/{up2['id']}", headers=admin).status_code == 404

    # Una previsualización solo la descarta quien la subió (o el admin)
    pdf = tmp_path / "prev.pdf"
    build(str(pdf), [(arpi, 7, [7])], aporte=4, asignatura=("FISICA COMPARADA",))
    prev = client.post("/api/uploads", headers=admin, files={"archivo": (pdf.name, pdf.open("rb"), "application/pdf")}).json()
    assert client.delete(f"/api/uploads/{prev['id']}", headers=dece).status_code == 403
    assert client.delete(f"/api/uploads/{prev['id']}", headers=admin).status_code == 204


def test_pdf_no_se_almacena(client, tmp_path):
    """Solo se guarda la información extraída: ni el PDF ni las filas de previsualización quedan en la base."""
    from scripts.make_sample_pdf import build

    d = MongoClient()["sat_test"]
    dece = login(client, "dece.dev@uets.edu.ec")
    admin = login(client, "admin.dev@uets.edu.ec")
    antes = d["fs.files"].count_documents({})
    pdf = tmp_path / "x.pdf"
    build(str(pdf), [("PONCE HIDALGO, MARCELO SEBASTIAN", 8, [8, 6])], aporte=1, asignatura=("QUIMICA SIN ARCHIVO",))
    up = client.post("/api/uploads", headers=dece, files={"archivo": (pdf.name, pdf.open("rb"), "application/pdf")}).json()
    assert d["fs.files"].count_documents({}) == antes and "fileId" not in up
    assert d.grade_upload_rows.count_documents({"uploadId": ObjectId(up["id"])}) == 1
    assert client.post(f"/api/uploads/{up['id']}/confirm", headers=dece, json={"aporte": 1}).status_code == 200
    assert d.grade_upload_rows.count_documents({"uploadId": ObjectId(up["id"])}) == 0
    assert d.grades.count_documents({"uploadId": ObjectId(up["id"])}) == 1

    # Una eliminación en curso no se puede lanzar dos veces
    d.grade_uploads.update_one({"_id": ObjectId(up["id"])}, {"$set": {"estado": "ELIMINANDO"}})
    assert client.delete(f"/api/uploads/{up['id']}/guardada", headers=admin).status_code == 409


def test_registrar_alumno_desde_carga(client, tmp_path):
    """Un alumno del PDF que no está en la BD se registra desde la previsualización y se vincula a sus filas."""
    from scripts.make_sample_pdf import build

    d = MongoClient()["sat_test"]
    dece = login(client, "dece.dev@uets.edu.ec")
    rector = login(client, "rector.dev@uets.edu.ec")
    pdf = tmp_path / "nuevo.pdf"
    build(str(pdf), [("NUEVO ALUMNO, JUAN PABLO", 6, [5, 8]), ("ABAD MESA, XAVIER EMILIO", 8, [8, 8])], aporte=1, asignatura=("FISICA NUEVOS",))
    up = client.post("/api/uploads", headers=dece, files={"archivo": (pdf.name, pdf.open("rb"), "application/pdf")}).json()
    assert up["resumen"]["sinCoincidencia"] == 1
    sin = client.get(f"/api/uploads/{up['id']}/sin-coincidencia", headers=dece).json()
    assert [(x["alumnoPdf"], x["filas"], x["curso"]) for x in sin] == [("NUEVO ALUMNO, JUAN PABLO", 1, "10")]
    assert client.get(f"/api/uploads/{up['id']}/filas?vista=sin", headers=dece).json()["total"] == 1
    fila = next(f for f in client.get(f"/api/uploads/{up['id']}/filas", headers=dece).json()["items"] if not f["studentId"])
    body = {"fila": fila["idx"], "apellidos": "Nuevo  Alumno", "nombres": "Juan Pablo", "cursoCodigo": "10 A"}
    url = f"/api/uploads/{up['id']}/registrar-alumno"
    assert client.post(url, headers=rector, json=body).status_code == 403  # solo lectura
    assert client.post(url, headers=dece, json={**body, "cursoCodigo": "99 Z"}).status_code == 400
    r = client.post(url, headers=dece, json=body)
    assert r.status_code == 201, r.text
    assert r.json()["filasVinculadas"] == 1 and r.json()["alumno"]["alumnoId"] < 0
    assert client.post(url, headers=dece, json=body).status_code == 409  # la fila ya está vinculada
    st = d.students.find_one({"nombreNormalizado": "NUEVO ALUMNO, JUAN PABLO"})
    assert st["curso"]["codigo"] == "10 A" and st["registroManual"]["uploadId"] == ObjectId(up["id"])
    prev = client.get(f"/api/uploads/{up['id']}", headers=dece).json()
    assert prev["resumen"]["sinCoincidencia"] == 0 and prev["resumen"]["emparejados"] == 2
    assert client.post(f"/api/uploads/{up['id']}/confirm", headers=dece, json={"aporte": 1}).status_code == 200
    assert d.grades.count_documents({"studentId": st["_id"]}) == 1
    assert d.alerts.find_one({"studentId": st["_id"]})["fase"] == 1


def test_reimportar_excel_no_duplica_alumno_registrado(client, tmp_path, monkeypatch):
    """Al reimportar el Excel, el alumno registrado a mano recibe su código real en vez de duplicarse."""
    import asyncio
    from pymongo import AsyncMongoClient
    from app.services import importer

    monkeypatch.setattr(importer, "read_students", lambda path, anio: [{
        "alumnoId": 777, "anioLectivo": anio, "nombres": "JUAN PABLO", "apellidos": "NUEVO ALUMNO",
        "nombreCompleto": "NUEVO ALUMNO, JUAN PABLO", "nombreNormalizado": "NUEVO ALUMNO, JUAN PABLO",
        "curso": parse_curso("EDUCACIÓN GENERAL BÁSICA Básica Superior 10 A"), "representantes": [],
    }])
    d = MongoClient()["sat_test"]
    antes = d.students.find_one({"nombreNormalizado": "NUEVO ALUMNO, JUAN PABLO"})
    assert antes and antes["alumnoId"] < 0
    asyncio.run(importer.import_students(AsyncMongoClient()["sat_test"], tmp_path / "x.xlsx", ANIO))
    docs = list(d.students.find({"nombreNormalizado": "NUEVO ALUMNO, JUAN PABLO"}))
    assert len(docs) == 1 and docs[0]["_id"] == antes["_id"] and docs[0]["alumnoId"] == 777


def test_pdf_con_varios_aportes_guarda_cada_hoja_en_su_aporte(client, tmp_path):
    """Un PDF con APORTE 1 y APORTE 2 no debe guardar todo en el aporte elegido (se pisarían las notas)."""
    import pypdfium2 as pdfium
    from scripts.make_sample_pdf import build

    d = MongoClient()["sat_test"]
    dece = login(client, "dece.dev@uets.edu.ec")
    al = "PONCE HIDALGO, MARCELO SEBASTIAN"
    build(str(tmp_path / "a1.pdf"), [(al, 8, [8, 6])], aporte=1, asignatura=("BIOLOGIA MIXTA",))
    build(str(tmp_path / "a2.pdf"), [(al, 7, [5, 5])], aporte=2, asignatura=("BIOLOGIA MIXTA",))
    out = pdfium.PdfDocument.new()
    for n in ("a1.pdf", "a2.pdf"):
        src = pdfium.PdfDocument(str(tmp_path / n))
        out.import_pages(src)
    out.save(str(tmp_path / "mixto.pdf"))
    pdf = tmp_path / "mixto.pdf"
    up = client.post("/api/uploads", headers=dece, files={"archivo": (pdf.name, pdf.open("rb"), "application/pdf")}).json()
    assert [h["aporte"] for h in up["hojas"]] == [1, 2]
    assert not any("aparece dos veces" in w for w in up["advertencias"])
    assert not any("aún no se ha cargado el aporte 1" in w for w in up["advertencias"])  # viene en el mismo PDF
    r = client.post(f"/api/uploads/{up['id']}/confirm", headers=dece, json={"aporte": 1})
    assert r.status_code == 200, r.text
    assert r.json()["aportes"] == [1, 2] and r.json()["guardados"] == 2
    st = d.students.find_one({"nombreCompleto": al})
    subj = d.subjects.find_one({"nombreNormalizado": "BIOLOGIA MIXTA"})
    notas = {g["aporte"]: g["nota"] for g in d.grades.find({"studentId": st["_id"], "subjectId": subj["_id"]})}
    assert notas == {1: 8, 2: 7}
    assert d.alerts.find_one({"studentId": st["_id"], "subjectId": subj["_id"]})["fase"] == 3  # 1 + 2 insumos < 7


def test_restore_base_pruebas(client):
    """Botón de restaurar (solo pruebas): borra todas las notas y lo derivado; conserva alumnos y usuarios."""
    d = MongoClient()["sat_test"]
    dece = login(client, "dece.dev@uets.edu.ec")
    admin = login(client, "admin.dev@uets.edu.ec")
    alumnos = d.students.count_documents({})
    assert d.grades.count_documents({}) > 0
    assert client.post("/api/admin/test/restore", headers=dece, json={"confirmar": "BORRAR"}).status_code == 403
    assert client.post("/api/admin/test/restore", headers=admin, json={"confirmar": "si"}).status_code == 400
    r = client.post("/api/admin/test/restore", headers=admin, json={"confirmar": "BORRAR"})
    assert r.status_code == 200, r.text
    assert r.json()["baseDatos"] == "sat_test"
    for c in ("grades", "grade_uploads", "alerts", "low_insumos", "grade_versions"):
        assert d[c].count_documents({}) == 0, c
    assert d.students.count_documents({}) == alumnos and d.allowed_users.count_documents({}) > 0


def test_importar_marca_retirados_sin_borrar(client, tmp_path, monkeypatch):
    """Quien no está en el Excel queda RETIRADO (con sus notas intactas); si vuelve a aparecer, se reactiva."""
    import asyncio
    from pymongo import AsyncMongoClient
    from app.services import importer

    d = MongoClient()["sat_test"]
    curso = parse_curso("EDUCACIÓN GENERAL BÁSICA Básica Superior 10 A")
    todos = [s for s in d.students.find({"anioLectivo": ANIO, "alumnoId": {"$gt": 0}})]
    quedan = [s for s in todos if s["alumnoId"] != 9000]
    sale = next(s for s in todos if s["alumnoId"] == 9000)
    notas_antes = d.grades.count_documents({"studentId": sale["_id"]})
    fila = lambda s, anio: {k: s[k] for k in ("alumnoId", "nombres", "apellidos", "nombreCompleto", "nombreNormalizado")} | {"anioLectivo": anio, "curso": curso, "representantes": []}
    monkeypatch.setattr(importer, "read_students", lambda path, anio: [fila(s, anio) for s in quedan])
    imp = lambda **kw: asyncio.run(importer.import_students(AsyncMongoClient()["sat_test"], tmp_path / "x.xlsx", ANIO, **kw))
    sin = imp()
    assert sin["noEstanEnExcel"] == 1 and sin["retirados"] == 0  # sin la opción solo informa
    res = imp(marcar_retirados=True)
    assert res["retirados"] == 1
    st = d.students.find_one({"_id": sale["_id"]})
    assert st["estado"] == "RETIRADO" and st["retiro"]["origen"] == "importacion"
    assert d.grades.count_documents({"studentId": sale["_id"]}) == notas_antes
    monkeypatch.setattr(importer, "read_students", lambda path, anio: [fila(s, anio) for s in todos])
    assert imp()["reactivados"] == 1
    assert d.students.find_one({"_id": sale["_id"]})["estado"] == "ACTIVO"


def test_anios_lectivos_cierre_definitivo(client, tmp_path):
    d = MongoClient()["sat_test"]
    admin, rector = login(client, "admin.dev@uets.edu.ec"), login(client, "rector.dev@uets.edu.ec")
    r = client.get("/api/school-years", headers=rector).json()
    assert r["vigente"] == ANIO and [y["codigo"] for y in r["anios"]] == [ANIO]
    sig = f"{int(ANIO[:4]) + 1}-{int(ANIO[:4]) + 2}"

    assert client.post("/api/school-years", headers=rector, json={"mesInicio": 9, "mesFin": 7}).status_code == 403
    assert client.post("/api/school-years", headers=admin, json={"mesInicio": 9, "mesFin": 9}).status_code == 400
    y = client.post("/api/school-years", headers=admin, json={"mesInicio": 5, "mesFin": 2, "anioInicio": 1999}).json()
    assert y["codigo"] == sig and y["estado"] == "ABIERTO"  # siempre el siguiente al último, no el que se pida
    assert client.patch(f"/api/school-years/{sig}", headers=admin, json={"mesInicio": 9, "mesFin": 7}).json()["mesInicio"] == 9

    # los datos de cada año se ven por separado
    curso = parse_curso("EDUCACIÓN GENERAL BÁSICA Básica Superior 10 A")
    nuevo = d.students.insert_one({"alumnoId": 9000, "anioLectivo": sig, "nombres": "X", "apellidos": "Y", "nombreCompleto": "Y, X", "nombreNormalizado": "Y, X", "curso": curso, "representantes": []}).inserted_id
    assert client.get(f"/api/students?anio={sig}", headers=rector).json()["total"] == 1
    assert client.get(f"/api/alerts?anio={sig}", headers=rector).json()["total"] == 0
    assert client.get("/api/alerts?anio=1990-1991", headers=rector).status_code == 404

    # retiro manual: no borra
    r = client.patch(f"/api/students/{nuevo}/estado", headers=admin, json={"estado": "RETIRADO", "motivo": "Cambio de colegio"})
    assert r.status_code == 200 and r.json()["estado"] == "RETIRADO"
    assert client.get(f"/api/students?anio={sig}", headers=rector).json()["retirados"] == 1

    # cierre: exige escribir el código, es definitivo y deja todo en solo lectura
    assert client.post(f"/api/school-years/{sig}/cerrar", headers=admin, json={"confirmar": "si"}).status_code == 400
    c = client.post(f"/api/school-years/{sig}/cerrar", headers=admin, json={"confirmar": sig}).json()
    assert c["estado"] == "CERRADO" and c["resumenCierre"]["alumnos"] == 1 and c["parametros"]["umbral"] == 7.0
    assert client.post(f"/api/school-years/{sig}/cerrar", headers=admin, json={"confirmar": sig}).status_code == 409
    assert client.patch(f"/api/school-years/{sig}", headers=admin, json={"mesInicio": 8, "mesFin": 6}).status_code == 409
    assert client.patch(f"/api/students/{nuevo}/estado", headers=admin, json={"estado": "ACTIVO"}).status_code == 409
    pdf = FIX
    r = client.post(f"/api/uploads?anio={sig}", headers=admin, files={"archivo": (pdf.name, pdf.open("rb"), "application/pdf")})
    assert r.status_code == 409 and "cerrado" in r.json()["detail"]
    assert client.post(f"/api/admin/import-students?anio={sig}", headers=admin, files={"archivo": ("a.xlsx", b"x", XLSX_CT)}).status_code == 409
    assert client.get(f"/api/students?anio={sig}", headers=rector).json()["total"] == 1  # se sigue pudiendo consultar
    # los parámetros del año cerrado quedan congelados
    client.put("/api/admin/params", headers=admin, json={"umbral": 8.0})
    assert client.get(f"/api/reports/comparativo?anio={sig}", headers=rector).json()["umbral"] == 7.0
    assert client.get(f"/api/reports/comparativo?anio={ANIO}", headers=rector).json()["umbral"] == 8.0
    client.put("/api/admin/params", headers=admin, json={"umbral": 7.0})
    # el año vigente sigue siendo el abierto
    assert client.get("/api/school-years", headers=rector).json()["vigente"] == ANIO


XLSX_CT = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def test_agregar_varios_usuarios_por_rol(client):
    admin = login(client, "admin.dev@uets.edu.ec")
    dece = login(client, "dece.dev@uets.edu.ec")
    texto = "psico.uno@uets.edu.ec\n PSICO.DOS@uets.edu.ec, psico.uno@uets.edu.ec; otro@gmail.com no-es-correo dece.dev@uets.edu.ec"
    assert client.post("/api/users/bulk", headers=dece, json={"texto": texto, "rol": "DECE"}).status_code == 403
    r = client.post("/api/users/bulk", headers=admin, json={"texto": texto, "rol": "DECE"})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["creados"] == ["psico.uno@uets.edu.ec", "psico.dos@uets.edu.ec"]
    assert res["existentes"] == [{"email": "dece.dev@uets.edu.ec", "rol": "DECE"}]
    assert res["invalidos"] == ["otro@gmail.com", "no-es-correo"]
    # un segundo administrador también puede administrar usuarios
    r = client.post("/api/users/bulk", headers=admin, json={"texto": "admin.dos@uets.edu.ec", "rol": "ADMIN"})
    assert r.json()["creados"] == ["admin.dos@uets.edu.ec"]
    usuarios = {u["email"]: u for u in client.get("/api/users", headers=admin).json()}
    assert usuarios["psico.dos@uets.edu.ec"]["rol"] == "DECE" and usuarios["psico.dos@uets.edu.ec"]["activo"]
    assert usuarios["admin.dos@uets.edu.ec"]["rol"] == "ADMIN"
    assert client.post("/api/users/bulk", headers=admin, json={"texto": "  ", "rol": "DECE"}).status_code == 400
