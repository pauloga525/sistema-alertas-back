"""Generación de reportes: tablero, riesgo múltiple, Excel (matriz de seguimiento) y PDF por alumno."""

import io
from datetime import UTC, datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.core.db import db
from app.services.alerts_service import annotate

ESTADO_TXT = {"PENDIENTE": "Pendiente", "CUMPLIDA": "Cumplida", "NO_CUMPLIDA": "No cumplida", "NO_REALIZADO": "No realizado", "NO_APLICA": "No aplica"}


async def dashboard(anio: str, params: dict) -> dict:
    d = db()
    por_fase = {str(x["_id"]): x["n"] async for x in await d.alerts.aggregate(
        [{"$match": {"anioLectivo": anio, "fase": {"$gt": 0}}}, {"$group": {"_id": "$fase", "n": {"$sum": 1}}}, {"$sort": {"_id": 1}}]
    )}
    por_estado = {x["_id"]: x["n"] async for x in await d.alerts.aggregate(
        [{"$match": {"anioLectivo": anio, "fase": {"$gt": 0}}}, {"$group": {"_id": "$estado", "n": {"$sum": 1}}}]
    )}
    por_curso = [
        {"curso": x["_id"], "alertas": x["n"], "faseMax": x["max"]}
        async for x in await d.alerts.aggregate(
            [
                {"$match": {"anioLectivo": anio, "fase": {"$gt": 0}}},
                {"$group": {"_id": "$curso", "n": {"$sum": 1}, "max": {"$max": "$fase"}}},
                {"$sort": {"n": -1}},
                {"$limit": 15},
            ]
        )
    ]
    por_asignatura = [
        {"asignatura": x["_id"], "alertas": x["n"]}
        async for x in await d.alerts.aggregate(
            [
                {"$match": {"anioLectivo": anio, "fase": {"$gt": 0}}},
                {"$group": {"_id": "$asignatura", "n": {"$sum": 1}}},
                {"$sort": {"n": -1}},
                {"$limit": 15},
            ]
        )
    ]
    vencidas = 0
    inobs = 0
    async for a in d.alerts.find({"anioLectivo": anio, "estado": "PENDIENTE"}, {"fases": 1, "fase": 1}):
        a = annotate(a, params)
        vencidas += bool(a["fasesVencidas"])
        inobs += bool(a["inobservancia"])
    return {
        "anioLectivo": anio,
        "alumnos": await d.students.count_documents({"anioLectivo": anio, "estado": {"$ne": "RETIRADO"}}),
        "retirados": await d.students.count_documents({"anioLectivo": anio, "estado": "RETIRADO"}),
        "alumnosConAlerta": len(await d.alerts.distinct("studentId", {"anioLectivo": anio, "fase": {"$gt": 0}})),
        "alertas": sum(por_fase.values()),
        "porFase": por_fase,
        "porEstado": por_estado,
        "porCurso": por_curso,
        "porAsignatura": por_asignatura,
        "conFasesVencidas": vencidas,
        "conInobservancia": inobs,
        "evidenciasPendientes": await d.low_insumos.count_documents({"anioLectivo": anio, "decision": None}),
        "cargas": await d.grade_uploads.count_documents({"anioLectivo": anio, "estado": "PROCESADA"}),
    }


async def multi_subject_risk(anio: str, umbral: float = 7.0) -> list[dict]:
    """Alumnos con promedio < umbral en 2 o más asignaturas (DECE de oficio / Junta de curso)."""
    pipeline = [
        {"$match": {"anioLectivo": anio, "nota": {"$ne": None}}},
        {"$group": {"_id": {"s": "$studentId", "m": "$subjectId"}, "prom": {"$avg": "$nota"}}},
        {"$match": {"prom": {"$lt": umbral}}},
        {"$group": {"_id": "$_id.s", "asignaturas": {"$push": {"subjectId": "$_id.m", "promedio": "$prom"}}, "n": {"$sum": 1}}},
        {"$match": {"n": {"$gte": 2}}},
        {"$sort": {"n": -1}},
    ]
    rows = [r async for r in await db().grades.aggregate(pipeline)]
    subjects = {s["_id"]: s["nombre"] for s in await db().subjects.find().to_list(None)}
    students = {
        s["_id"]: s
        for s in await db().students.find({"_id": {"$in": [r["_id"] for r in rows]}}, {"nombreCompleto": 1, "curso": 1}).to_list(None)
    }
    out = []
    for r in rows:
        st = students.get(r["_id"], {})
        out.append(
            {
                "studentId": str(r["_id"]),
                "alumno": st.get("nombreCompleto"),
                "curso": st.get("curso", {}).get("codigo"),
                "n": r["n"],
                "asignaturas": [{"asignatura": subjects.get(a["subjectId"]), "promedio": round(a["promedio"], 2)} for a in r["asignaturas"]],
            }
        )
    return out


def _hdr(ws, headers: list[str]) -> None:
    ws.append(headers)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F4E79")
        c.alignment = Alignment(wrap_text=True, vertical="center")
    ws.freeze_panes = "A2"


async def alerts_excel(filtro: dict, params: dict) -> bytes:
    alerts = [annotate(a, params) for a in await db().alerts.find(filtro).sort([("curso", 1), ("alumno", 1)]).to_list(None)]
    wb = Workbook()
    ws = wb.active
    ws.title = "Matriz de seguimiento"
    _hdr(ws, ["Curso", "Estudiante", "Asignatura", "Docente", "Tipo", "Insumos < 7 (aporte-insumo: nota)", "Fase", "Estado", "Fases pendientes", "Fases vencidas", "Inobservancia"])
    for a in alerts:
        pend = [k for k, v in a.get("fases", {}).items() if v.get("vigente", True) and not v["completa"]]
        ws.append(
            [
                a.get("curso"),
                a.get("alumno"),
                a.get("asignatura"),
                a.get("docente"),
                a.get("tipo"),
                ", ".join(f"A{t['aporte']}-In{t['insumo']}: {t['valor']:g}" for t in a.get("triggers", [])),
                a.get("fase"),
                a.get("estado"),
                ", ".join(pend),
                ", ".join(map(str, a["fasesVencidas"])),
                ", ".join(map(str, a["inobservancia"])),
            ]
        )
    ws2 = wb.create_sheet("Checklist por fase")
    _hdr(ws2, ["Curso", "Estudiante", "Asignatura", "Fase", "Responsable", "Acción", "Anexo", "Obligatorio", "Estado", "Fecha ejecución", "Observación", "Confirmado por", "Adjuntos"])
    for a in alerts:
        for k, ph in sorted(a.get("fases", {}).items(), key=lambda kv: (kv[0] == "cierre", kv[0])):
            if not ph.get("vigente", True):
                continue
            for it in ph["items"]:
                ws2.append(
                    [
                        a.get("curso"), a.get("alumno"), a.get("asignatura"), k, it["actor"], it["descripcion"], it.get("anexo"),
                        "Sí" if it.get("obligatorio", True) else "Condicional", ESTADO_TXT.get(it["estado"], it["estado"]),
                        it.get("fechaEjecucion") or "", it.get("observacion") or "", it.get("confirmadoPor") or "",
                        len(it.get("adjuntos", [])),
                    ]
                )
    for sheet, widths in ((ws, [9, 38, 30, 30, 10, 40, 6, 12, 14, 12, 12]), (ws2, [9, 34, 26, 6, 16, 70, 8, 12, 12, 14, 30, 28, 9])):
        for i, w in enumerate(widths):
            sheet.column_dimensions[chr(65 + i)].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def student_pdf(student_id, params: dict) -> bytes:
    d = db()
    s = await d.students.find_one({"_id": student_id})
    alerts = [annotate(a, params) for a in await d.alerts.find({"studentId": student_id}).to_list(None)]
    lows = await d.low_insumos.find({"studentId": student_id}).to_list(None)
    styles = getSampleStyleSheet()
    small = styles["BodyText"].clone("small", fontSize=8, leading=10)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=1.5 * cm, rightMargin=1.5 * cm, topMargin=1.5 * cm, bottomMargin=1.5 * cm)
    el = [
        Paragraph("Unidad Educativa Técnico Salesiano — Alerta Temprana de Bajos Resultados", styles["Title"]),
        Paragraph(f"<b>Estudiante:</b> {s['nombreCompleto']} &nbsp; <b>Cédula:</b> {s.get('cedula','')}", styles["Normal"]),
        Paragraph(f"<b>Curso:</b> {s['curso']['nombre']} &nbsp; <b>Año lectivo:</b> {s['anioLectivo']}", styles["Normal"]),
    ]
    reps = s.get("representantes", [])
    if reps:
        el.append(Paragraph("<b>Representantes:</b> " + "; ".join(
            f"{r['nombres']} {r['apellidos']}{' (Rep. legal)' if r.get('representanteLegal') else ''} — {', '.join(r.get('telefonos', []))} {r.get('email','')}"
            for r in reps), small))
    el.append(Paragraph(f"Generado: {datetime.now(UTC).strftime('%Y-%m-%d %H:%M')} UTC", small))
    el.append(Spacer(1, 10))
    if not alerts:
        el.append(Paragraph("El estudiante no registra alertas.", styles["Normal"]))
    for a in sorted(alerts, key=lambda x: -x.get("fase", 0)):
        el.append(Paragraph(f"{a['asignatura']} — Fase {a['fase']} ({a['estado']}) — Docente: {a.get('docente','')}", styles["Heading3"]))
        al_lows = [l for l in lows if l["subjectId"] == a["subjectId"]]
        if al_lows:
            data = [["Aporte", "Insumo", "Nota", "Evidencia", "Modelo", "Decisión", "Cuenta"]]
            for l in sorted(al_lows, key=lambda x: (x["aporte"], x["insumo"])):
                pred = l.get("prediccion") or {}
                dec = l.get("decision") or {}
                data.append([
                    l["aporte"], f"In{l['insumo']}", f"{l['valor']:g}", Paragraph(l.get("evidencia") or "—", small),
                    "" if not pred else ("Válido" if pred["valido"] else "No válido"),
                    "" if not dec else ("Válido" if dec["valido"] else "No válido"),
                    "Sí" if l.get("cuentaParaFase", True) else "No",
                ])
            t = Table(data, colWidths=[1.3 * cm, 1.3 * cm, 1.2 * cm, 7 * cm, 2 * cm, 2 * cm, 1.4 * cm], repeatRows=1)
            t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.3, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1F4E79")),
                                   ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("FONTSIZE", (0, 0), (-1, -1), 7), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
            el += [t, Spacer(1, 6)]
        for k, ph in sorted(a.get("fases", {}).items(), key=lambda kv: (kv[0] == "cierre", kv[0])):
            if not ph.get("vigente", True):
                continue
            el.append(Paragraph(f"<b>Fase {k}</b> — {'Completa' if ph['completa'] else 'Pendiente'}", small))
            data = [["Responsable", "Acción", "Anexo", "Estado", "Fecha", "Confirmado por"]]
            for it in ph["items"]:
                data.append([it["actor"], Paragraph(it["descripcion"] + ("" if it.get("obligatorio", True) else " <i>(condicional)</i>"), small),
                             it.get("anexo", ""), ESTADO_TXT.get(it["estado"], it["estado"]), it.get("fechaEjecucion") or "", it.get("confirmadoPor") or ""])
            t = Table(data, colWidths=[2.4 * cm, 7.6 * cm, 1.3 * cm, 1.9 * cm, 1.8 * cm, 3.2 * cm], repeatRows=1)
            t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.3, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#DDEBF7")),
                                   ("FONTSIZE", (0, 0), (-1, -1), 7), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
            el += [t, Spacer(1, 6)]
    doc.build(el)
    return buf.getvalue()
