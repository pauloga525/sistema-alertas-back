"""Importa el listado de alumnos (Excel exportado de Esemtia) a MongoDB.

El Excel trae caracteres dañados (U+FFFD '�' en lugar de Ó, Á, Ñ...). Se reparan los textos de curso con
un diccionario y, en los nombres, el '�' se guarda como comodín '?' en `nombreNormalizado` para que el
emparejamiento con el PDF (que sí trae tildes) funcione.
Se omiten a propósito los datos bancarios / forma de pago (no son necesarios para el sistema).
"""

import re
from datetime import UTC, datetime
from pathlib import Path

import openpyxl
from pymongo import UpdateOne

from app.core.text import normalize

BAD = "�"
REPAIRS = {
    "EDUCACI�N": "EDUCACIÓN",
    "B�SICA": "BÁSICA",
    "B�sica": "Básica",
    "Inform�tica": "Informática",
    "El�ctricas": "Eléctricas",
    "Automatizaci�n": "Automatización",
    "M�quinas": "Máquinas",
    "Met�licas": "Metálicas",
    "Mecatr�nica": "Mecatrónica",
    "Mec�nica": "Mecánica",
}

RE_EGB = re.compile(r"^EDUCACI.N GENERAL B.SICA\s+(?P<sub>.+?)\s+(?P<grado>\d+)\s+(?P<par>[A-Z0-9]+)\s*$", re.I)
RE_BACH = re.compile(r"^BACHILLERATO\s+(?P<esp>.+?)\s+(?P<grado>\d)\s+(?P<par>.+?)\s*$", re.I)


def repair(s: str | None) -> str:
    if s is None:
        return ""
    s = str(s)
    for bad, good in REPAIRS.items():
        s = s.replace(bad, good)
    return re.sub(r"\s+", " ", s).strip()


def name_key(primer: str | None, segundo: str | None, nombres: str | None) -> str:
    ap = " ".join(str(p).strip() for p in (primer, segundo) if p and str(p).strip())
    raw = f"{ap}, {nombres or ''}".replace(BAD, "?")
    return normalize(raw)


def parse_curso(raw: str | None) -> dict:
    text = repair(raw)
    m = RE_EGB.match(text)
    if m:
        return {
            "nombre": text,
            "etapa": "EDUCACIÓN GENERAL BÁSICA",
            "subnivel": m["sub"],
            "grado": m["grado"],
            "paralelo": m["par"].upper(),
            "codigo": f"{m['grado']} {m['par'].upper()}",
        }
    m = RE_BACH.match(text)
    if m:
        return {
            "nombre": text,
            "etapa": "BACHILLERATO",
            "subnivel": m["esp"],
            "grado": m["grado"],
            "paralelo": m["par"].upper(),
            "codigo": f"{m['grado']} {m['par'].upper()}",
        }
    return {"nombre": text, "etapa": "", "subnivel": "", "grado": "", "paralelo": "", "codigo": text}


def _str(v) -> str:
    return "" if v is None else str(v).strip()


def _parent(row: tuple, h: dict[str, int], suffix: str) -> dict | None:
    """suffix = 'Padre' | 'Madre'."""
    nombre = _str(row[h[f"Nombre {suffix}"]])
    if not nombre:
        return None
    return {
        "id": row[h[f"Id {suffix}"]],
        "nombres": nombre,
        "apellidos": " ".join(
            x for x in (_str(row[h[f"Primer Apellido {suffix}"]]), _str(row[h[f"Segundo Apellido {suffix}"]])) if x
        ),
        "cedula": _str(row[h[f"Num documento {suffix}"]]),
        "telefonos": [t for t in _str(row[h[f"Teléfonos {suffix}"]]).split("/") if t.strip()],
        "email": _str(row[h[f"Mail {suffix}"]]).lower(),
        "direccion": _str(row[h[f"Dirección {suffix}"]]),
        "representanteLegal": _str(row[h[f"Representante Legal {suffix}"]]).upper() == "SI",
    }


def read_students(path: str | Path, anio_lectivo: str) -> list[dict]:
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb.worksheets[0]
    rows = ws.iter_rows(values_only=True)
    header = [repair(c) for c in next(rows)]
    h: dict[str, int] = {}
    for i, name in enumerate(header):
        h.setdefault(name, i)  # "Tipo documento" se repite; nos quedamos con la primera
    out = []
    for row in rows:
        if not row or row[h["Alumno Id"]] is None:
            continue
        primer, segundo, nombres = _str(row[h["Primer Apellido"]]), _str(row[h["Segundo Apellido"]]), _str(row[h["Nombre"]])
        padres = [p for p in (_parent(row, h, "Padre"), _parent(row, h, "Madre")) if p]
        out.append(
            {
                "alumnoId": int(row[h["Alumno Id"]]),
                "anioLectivo": anio_lectivo,
                "cedula": _str(row[h["Num documento"]]),
                "nombres": nombres,
                "apellidos": " ".join(x for x in (primer, segundo) if x),
                "nombreCompleto": f"{' '.join(x for x in (primer, segundo) if x)}, {nombres}",
                "nombreNormalizado": name_key(primer, segundo, nombres),
                "tieneCaracteresDanados": BAD in (primer + segundo + nombres),
                "sexo": _str(row[h["Sexo"]]),
                "fechaNacimiento": _str(row[h["Fecha Nacimiento"]]),
                "email": _str(row[h["E-mail"]]).lower(),
                "curso": parse_curso(row[h["Curso"]]),
                "representantes": padres,
            }
        )
    wb.close()
    return out


async def import_students(database, path: str | Path, anio_lectivo: str, marcar_retirados: bool = False) -> dict:
    """Crea/actualiza los alumnos del año. Nunca borra: quien ya no está en el Excel puede marcarse RETIRADO
    (con `marcar_retirados`), y conserva sus notas, alertas y tareas confirmadas."""
    students = read_students(path, anio_lectivo)
    now = datetime.now(UTC)
    # Alumnos registrados a mano desde una carga (código provisional < 0): si el Excel ya los trae,
    # se les asigna su código real para que la importación los actualice en lugar de duplicarlos.
    por_nombre = {s["nombreNormalizado"]: s["alumnoId"] for s in students}
    async for m in database.students.find({"anioLectivo": anio_lectivo, "alumnoId": {"$lt": 0}}, {"nombreNormalizado": 1}):
        real = por_nombre.get(m["nombreNormalizado"])
        if real is not None and not await database.students.find_one({"alumnoId": real, "anioLectivo": anio_lectivo}, {"_id": 1}):
            await database.students.update_one({"_id": m["_id"]}, {"$set": {"alumnoId": real}})
    ops = [
        UpdateOne(
            {"alumnoId": s["alumnoId"], "anioLectivo": anio_lectivo},
            {"$set": {**s, "actualizadoEn": now}, "$setOnInsert": {"creadoEn": now}},
            upsert=True,
        )
        for s in students
    ]
    res = await database.students.bulk_write(ops, ordered=False) if ops else None
    ids = [s["alumnoId"] for s in students]
    # Quien vuelve a aparecer en el Excel y había sido retirado por una importación anterior, se reactiva.
    # Los retiros hechos a mano por el admin se respetan.
    reactivados = (
        await database.students.update_many(
            {"anioLectivo": anio_lectivo, "alumnoId": {"$in": ids}, "estado": "RETIRADO", "retiro.origen": "importacion"},
            {"$set": {"estado": "ACTIVO"}, "$unset": {"retiro": ""}},
        )
    ).modified_count
    ausentes_f = {"anioLectivo": anio_lectivo, "alumnoId": {"$nin": ids, "$gt": 0}, "estado": {"$ne": "RETIRADO"}}
    ausentes = await database.students.count_documents(ausentes_f)
    retirados = 0
    if marcar_retirados and ausentes and ids:
        retiro = {"fecha": now.date().isoformat(), "motivo": "No aparece en el listado importado", "origen": "importacion"}
        retirados = (await database.students.update_many(ausentes_f, {"$set": {"estado": "RETIRADO", "retiro": retiro}})).modified_count
    return {
        "leidos": len(students),
        "insertados": res.upserted_count if res else 0,
        "actualizados": res.modified_count if res else 0,
        "cursos": len({s["curso"]["nombre"] for s in students}),
        "noEstanEnExcel": ausentes,
        "retirados": retirados,
        "reactivados": reactivados,
    }
