"""Genera un PDF de muestra con el mismo formato de la plantilla de notas (para pruebas y demo en DEV).

Uso: python -m scripts.make_sample_pdf salida.pdf [--aporte 1] [--curso 10] [--grupo A] [--asignatura "..."]
Si no se pasan filas, usa las de la plantilla de ejemplo (10mo, Cívica y Acompañamiento Integral).
"""

import argparse

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

SAMPLE = [
    ("ABAD MESA, XAVIER EMILIO", 8.5, [7, 10]),
    ("CABEZAS PRADO, DANIELA ELIZABETH", 10, [10, 10]),
    ("CAICEDO ARIAS, ANDRES SEBASTIAN", 10, [10, 10]),
    ("CAJAL CORREA, ANTHONY ALEXANDER", 8.25, [9, 7.5]),
    ("CALDAS CRUZ, MATIAS SEBASTIAN", 8.5, [10, 7]),
    ("CALVO ARMAS, MATIAS ALEJANDRO", 7.5, [7, 8]),
    ("CALVO URIBE, DIEGO FERNANDO", 8.75, [10, 7.5]),
    ("CAMPOS ROSALES, FABRICIO ISMAEL", 9.5, [10, 9]),
    ("CARRERA CASTRO, MATEO NICOLAS", 7.25, [7, 7.5]),
    ("MACIAS CORONEL, DYLAN NICOLAS", 7.25, [7, 7.5]),
    ("MONTES BLANCO, CRISTIAN ALEXANDER", 8, [7, 9]),
    ("NUÑEZ FARIAS, DANIEL FERNANDO", 6, [7, 5]),
    ("PAREDES MERA, EMILIO SEBASTIAN", 7.5, [7, 8]),
    ("PONCE HIDALGO, MARCELO SEBASTIAN", 10, [10, 10]),
]


def fmt(v: float) -> str:
    return f"{v:g}"


def draw_sheet(c, rows, aporte=1, curso="10", grupo="A", asignatura=("CÍVICA Y ACOMPAÑAMIENTO", "INTEGRAL"),
               profesor="DIEGO PATRICIO ESTRADA TORRES", etapa="EDUCACIÓN GENERAL BÁSICA", cols=None) -> None:
    """Dibuja una hoja (1+ páginas). Un nombre con "|" se parte en dos líneas, como hace la plataforma.
    Cada fila puede traer su propio grupo como 4.º elemento: (nombre, nota, insumos, grupo)."""
    W, H = A4
    cols = cols or (["Grupo", "Nota"] + [f"In{i}" for i in range(1, 8)] + ["RP"])
    x_name, x0, cw = 30, 215, 32
    rows = list(rows)
    per_page = 30
    for p in range(0, len(rows), per_page):
        y = H - 50
        c.setFont("Helvetica-Bold", 8)
        c.drawString(220, y, "PROFESOR:"); c.setFont("Helvetica", 8); c.drawString(270, y, profesor)
        y -= 14
        c.setFont("Helvetica-Bold", 8); c.drawString(220, y, "ASIGNATURA:")
        c.setFont("Helvetica", 8); c.drawString(280, y, asignatura[0])
        c.setFont("Helvetica-Bold", 8); c.drawString(420, y, "EVALUACIÓN:")
        c.setFont("Helvetica", 8); c.drawString(478, y, f"APORTE {aporte}")
        if len(asignatura) > 1:
            y -= 10
            c.drawString(280, y, asignatura[1])
        y -= 16
        c.setFont("Helvetica-Bold", 8); c.drawString(220, y, "ETAPA:")
        c.setFont("Helvetica", 8); c.drawString(255, y, etapa)
        c.setFont("Helvetica-Bold", 8); c.drawString(420, y, "CURSO:")
        c.setFont("Helvetica", 8); c.drawString(455, y, curso)
        y -= 30
        c.setFont("Helvetica", 8)
        c.drawString(x_name + 60, y, "Alumnos")
        for i, col in enumerate(cols):
            c.drawCentredString(x0 + i * cw + cw / 2, y, col)
        c.line(x_name, y - 4, x0 + len(cols) * cw, y - 4)
        for row in rows[p : p + per_page]:
            name, nota, ins = row[:3]
            g = row[3] if len(row) > 3 else grupo
            y -= 14
            if "|" in name:
                first, second = name.split("|", 1)
                c.drawString(x_name, y + 4, first.strip())
                c.drawString(x_name, y - 4, second.strip())
                y -= 4
            else:
                c.drawString(x_name, y, name)
            c.drawCentredString(x0 + cw / 2, y, g)
            c.drawCentredString(x0 + cw + cw / 2, y, fmt(nota))
            for j, v in enumerate(ins):
                c.drawCentredString(x0 + (2 + j) * cw + cw / 2, y, fmt(v))
            c.line(x_name, y - 6, x0 + len(cols) * cw, y - 6)
            if "|" in name:
                y -= 4
        c.showPage()


def build(path: str, rows, **kw) -> None:
    c = canvas.Canvas(path, pagesize=A4)
    draw_sheet(c, rows, **kw)
    c.save()


def build_multi(path: str, sheets: list[dict]) -> None:
    """Varias hojas en un PDF, como el export real (asignatura x profesor x paralelo)."""
    c = canvas.Canvas(path, pagesize=A4)
    for sh in sheets:
        sh = dict(sh)
        draw_sheet(c, sh.pop("rows"), **sh)
    c.save()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("salida")
    ap.add_argument("--aporte", type=int, default=1)
    ap.add_argument("--curso", default="10")
    ap.add_argument("--grupo", default="A")
    a = ap.parse_args()
    build(a.salida, SAMPLE, aporte=a.aporte, curso=a.curso, grupo=a.grupo)
    print("PDF generado:", a.salida)
