"""Extrae calificaciones de los PDF de la plataforma académica.

Un PDF real contiene MUCHAS hojas (p. ej. todo 10.º: cada asignatura x profesor x paralelo, ~300 páginas).
Cada página repite el encabezado:
    PROFESOR: ...            ASIGNATURA: ... (puede ocupar 2 líneas)     EVALUACIÓN: APORTE n
    ETAPA: ...               CURSO: n
    Tabla: Alumnos | Grupo | Nota | In1 .. In7 | RP        (+ fila final "Promedio")
Las páginas consecutivas con el mismo encabezado forman una hoja. Las hojas sin columnas In1..In7
(COMPORTAMENTAL con C1..C9, o la nota resumen de una asignatura compuesta) se reportan como omitidas.

Las columnas se ubican por la posición X de sus encabezados (las celdas vacías no desplazan valores).
Los nombres largos ocupan dos líneas: cada fragmento de nombre se asigna a la fila de datos más cercana.
Se usa pdfium para extraer palabras (~60x más rápido que pdfminer: 300 páginas en ~2 s).
"""

import re
from dataclasses import asdict, dataclass, field

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from app.core.text import normalize

COLS = ["Grupo", "Nota", "In1", "In2", "In3", "In4", "In5", "In6", "In7", "RP"]
NUM = re.compile(r"^\d{1,2}(?:[.,]\d{1,3})?$")  # Bachillerato trae notas con 3 decimales (8.501)
NAME_TO_ROW_MAX = 10.0  # pt: distancia vertical máxima entre un fragmento de nombre y su fila


class PdfFormatError(ValueError):
    pass


@dataclass
class Row:
    alumno: str
    grupo: str
    nota: float | None
    insumos: list[dict]  # [{"n": 1, "valor": 7.0}]
    rp: float | None


@dataclass
class ParsedSheet:
    profesor: str = ""
    asignatura: str = ""
    evaluacion: str = ""
    aporte: int | None = None
    etapa: str = ""
    curso: str = ""
    paginas: list[int] = field(default_factory=list)  # [primera, última] (1-based)
    omitida: str | None = None  # motivo si la hoja no tiene insumos
    filas: list[Row] = field(default_factory=list)
    advertencias: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ParsedPdf:
    hojas: list[ParsedSheet] = field(default_factory=list)
    paginas: int = 0
    advertencias: list[str] = field(default_factory=list)

    @property
    def validas(self) -> list[ParsedSheet]:
        return [h for h in self.hojas if not h.omitida]


def _num(s: str | None) -> float | None:
    if s is None:
        return None
    s = s.strip()
    if not s or not NUM.match(s):
        return None
    v = float(s.replace(",", "."))
    return v if 0 <= v <= 10 else None


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _dedupe_profesor(p: str) -> str:
    """La plataforma a veces repite el nombre: 'JUAN PEREZ, JUAN PEREZ' -> 'JUAN PEREZ'."""
    uniq: list[str] = []
    for x in (x.strip() for x in p.split(",")):
        if x and normalize(x) not in {normalize(u) for u in uniq}:
            uniq.append(x)
    return ", ".join(uniq)


def parse_header(text: str) -> dict:
    lines = [l.rstrip() for l in text.splitlines()]
    h = {"profesor": "", "asignatura": "", "evaluacion": "", "etapa": "", "curso": ""}
    for i, line in enumerate(lines):
        if line.strip().startswith("Alumnos"):
            break
        u = normalize(line)
        if m := re.search(r"PROFESOR\s*:\s*(.*)", line, re.I):
            h["profesor"] = _dedupe_profesor(_clean(m.group(1)))
        if "ASIGNATURA" in u:
            m = re.search(r"ASIGNATURA\s*:\s*(.+?)(?:\s+EVALUACI.N\s*:\s*(.+))?$", line, re.I)
            if m:
                asig = m.group(1)
                if m.group(2):
                    h["evaluacion"] = _clean(m.group(2))
                # continuación de la asignatura en las líneas siguientes (hasta 3 en Bachillerato técnico),
                # hasta la próxima línea "CAMPO:" (ETAPA) o la tabla
                for nxt in lines[i + 1 : i + 4]:
                    if ":" in nxt or not nxt.strip() or nxt.strip().startswith("Alumnos"):
                        break
                    asig += " " + nxt
                h["asignatura"] = _clean(asig)
        elif m := re.search(r"EVALUACI.N\s*:\s*(.+)", line, re.I):
            h["evaluacion"] = _clean(m.group(1))
        if m := re.search(r"ETAPA\s*:\s*(.+?)(?:\s+CURSO\s*:\s*(\S+))?\s*$", line, re.I):
            h["etapa"] = _clean(m.group(1))
            if m.group(2):
                h["curso"] = m.group(2).strip()
        elif m := re.search(r"CURSO\s*:\s*(\S+)", line, re.I):
            h["curso"] = m.group(1).strip()
    return h


_SKIP_CHARS = (chr(0), chr(0xFFFE), chr(0xFFFF))


def _page_words(page) -> list[dict]:
    """Palabras con caja {text, x0, x1, top, bottom} (origen arriba-izquierda, como pdfplumber)."""
    height = page.get_height()
    tp = page.get_textpage()
    words: list[dict] = []
    cur: dict | None = None
    for i in range(tp.count_chars()):
        ch = chr(pdfium_c.FPDFText_GetUnicode(tp, i))
        if ch.isspace() or ch in _SKIP_CHARS:
            cur = None
            continue
        left, bottom, right, top = tp.get_charbox(i, loose=True)
        top, bottom = height - top, height - bottom
        if cur and abs(cur["top"] - top) < 2 and -1 <= left - cur["x1"] < 1.0:
            cur["text"] += ch
            cur["x1"] = right
            cur["bottom"] = max(cur["bottom"], bottom)
        else:
            cur = {"text": ch, "x0": left, "x1": right, "top": top, "bottom": bottom}
            words.append(cur)
    tp.close()
    return words


def _lines_text(words: list[dict]) -> str:
    return "\n".join(" ".join(w["text"] for w in line) for line in _group_lines(words))


def _group_lines(words: list[dict], tol: float = 3.0) -> list[list[dict]]:
    lines: list[list[dict]] = []
    for w in sorted(words, key=lambda w: (round(w["top"]), w["x0"])):
        if lines and abs(lines[-1][0]["top"] - w["top"]) <= tol:
            lines[-1].append(w)
        else:
            lines.append([w])
    return [sorted(l, key=lambda w: w["x0"]) for l in lines]


def _parse_page_rows(words: list[dict]) -> tuple[list[Row], list[str], str | None]:
    """Devuelve (filas, advertencias, motivo_omision). motivo != None si la página no tiene insumos."""
    header = None
    for line in _group_lines(words):
        texts = [w["text"] for w in line]
        if "Alumnos" in texts and "Nota" in texts:
            header = line
            break
    if header is None:
        return [], [], "sin tabla de alumnos"
    texts = [w["text"] for w in header]
    if "In1" not in texts:
        otras = [t for t in texts if t not in ("Alumnos", "Grupo", "Nota")]
        return [], [], "sin columnas In1..In7" + (f" (columnas {' '.join(otras[:3])}…)" if otras else " (solo Nota)")
    centers = {w["text"]: (w["x0"] + w["x1"]) / 2 for w in header if w["text"] in COLS}
    if "Grupo" not in centers or "Nota" not in centers:
        raise PdfFormatError("No se encontraron las columnas Grupo/Nota en el encabezado de la tabla")
    grupo_c, nota_c = centers["Grupo"], centers["Nota"]
    split_x = (grupo_c + nota_c) / 2
    num_cols = sorted(((k, v) for k, v in centers.items() if k != "Grupo"), key=lambda kv: kv[1])
    header_bottom = max(w["bottom"] for w in header)

    # Separa fragmentos de nombre de los datos (grupo + celdas numéricas), que definen las filas.
    name_words: list[dict] = []
    data_words: list[dict] = []
    for w in words:
        if w["top"] <= header_bottom:
            continue
        cx = (w["x0"] + w["x1"]) / 2
        if cx < split_x and not (abs(cx - grupo_c) <= 12 and len(w["text"]) <= 4):
            name_words.append(w)
        else:
            data_words.append(w)

    anchors = [{"top": sum(w["top"] for w in l) / len(l), "data": l, "names": []} for l in _group_lines(data_words)]
    for w in name_words:
        if not anchors:
            break
        best = min(anchors, key=lambda a: abs(a["top"] - w["top"]))
        if abs(best["top"] - w["top"]) <= NAME_TO_ROW_MAX:
            best["names"].append(w)

    rows: list[Row] = []
    warns: list[str] = []
    for a in anchors:
        alumno = _clean(" ".join(w["text"] for l in _group_lines(a["names"]) for w in l))
        if not alumno or "," not in alumno:
            continue  # fila "Promedio", pie de página u otra línea
        cells: dict[str, str] = {}
        for w in a["data"]:
            cx = (w["x0"] + w["x1"]) / 2
            if cx < split_x:
                cells.setdefault("Grupo", w["text"])
                continue
            col = min(num_cols, key=lambda kv: abs(kv[1] - cx))[0]
            cells[col] = (cells.get(col, "") + " " + w["text"]).strip()
        insumos = []
        for n in range(1, 8):
            raw = cells.get(f"In{n}")
            if not raw:
                continue
            v = _num(raw)
            if v is None:
                warns.append(f"{alumno}: valor no numérico en In{n} ('{raw}')")
                continue
            insumos.append({"n": n, "valor": v})
        rows.append(
            Row(
                alumno=alumno,
                grupo=cells.get("Grupo", "").strip(),
                nota=_num(cells.get("Nota")),
                insumos=insumos,
                rp=_num(cells.get("RP")),
            )
        )
    return rows, warns, None


_ETIQUETAS = re.compile(r"\b(PROFESOR|ASIGNATURA|EVALUACION|ETAPA|CURSO|ALUMNOS|PROMEDIO)\b")


def _sin_datos_de_encabezado(rows: list[Row], hoja: "ParsedSheet", warns: list[str]) -> list[Row]:
    """Descarta filas que en realidad son datos del encabezado (p. ej. el nombre del profesor), nunca un alumno."""
    prof = set(normalize(hoja.profesor).replace(",", " ").split())
    out = []
    for r in rows:
        nombre = normalize(r.alumno)
        palabras = set(nombre.replace(",", " ").split())
        if _ETIQUETAS.search(nombre) or (len(prof) >= 2 and palabras == prof):
            warns.append(f"Se ignoró la fila '{r.alumno}': es parte del encabezado, no un alumno")
            continue
        out.append(r)
    return out


def parse_pdf(data: bytes) -> ParsedPdf:
    try:
        pdf = pdfium.PdfDocument(data)
    except Exception as e:  # noqa: BLE001
        raise PdfFormatError(f"No se pudo abrir el PDF: {e}") from e
    out = ParsedPdf()
    try:
        if len(pdf) == 0:
            raise PdfFormatError("El PDF no tiene páginas")
        out.paginas = len(pdf)
        current: ParsedSheet | None = None
        current_key = None
        for pno in range(1, len(pdf) + 1):
            page = pdf[pno - 1]
            words = _page_words(page)
            page.close()
            if pno == 1 and not words:
                raise PdfFormatError("El PDF no contiene texto (¿es una imagen escaneada?)")
            h = parse_header(_lines_text(words))
            key = tuple(h.values())
            if current is None or key != current_key:
                current = ParsedSheet(
                    profesor=h["profesor"], asignatura=h["asignatura"], evaluacion=h["evaluacion"],
                    etapa=h["etapa"], curso=h["curso"], paginas=[pno, pno],
                )
                if m := re.search(r"APORTE\s*(\d)", normalize(h["evaluacion"])):
                    current.aporte = int(m.group(1))
                out.hojas.append(current)
                current_key = key
            current.paginas[1] = pno
            rows, warns, motivo = _parse_page_rows(words)
            rows = _sin_datos_de_encabezado(rows, current, warns)
            current.filas.extend(rows)
            current.advertencias.extend(warns)
            current.omitida = motivo if (motivo and not current.filas) else None
    finally:
        pdf.close()
    for h in out.validas:
        if not h.asignatura:
            h.advertencias.append("No se detectó la ASIGNATURA en el encabezado")
        if h.aporte is None:
            h.advertencias.append("No se detectó el número de APORTE")
    if not out.validas:
        raise PdfFormatError("No se encontró ninguna tabla de alumnos con insumos (encabezado 'Alumnos | Grupo | Nota | In1...')")
    aportes = {h.aporte for h in out.validas if h.aporte}
    if len(aportes) > 1:
        out.advertencias.append(f"El PDF mezcla aportes {sorted(aportes)}; cada hoja se guardará en su propio aporte")
    return out
