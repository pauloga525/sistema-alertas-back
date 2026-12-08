from pathlib import Path

import os

import pytest

from app.services.classifier import anonymize, load_seed, rule_score, train
from app.services.importer import name_key, parse_curso
from app.services.matcher import Matcher
from app.services.pdf_parser import PdfFormatError, parse_header, parse_pdf

FIX = Path(__file__).parent / "fixtures" / "plantilla_10A_aporte1.pdf"


def test_parse_pdf_plantilla():
    r = parse_pdf(FIX.read_bytes())
    assert len(r.hojas) == 1
    s = r.hojas[0]
    assert s.profesor == "DIEGO PATRICIO ESTRADA TORRES"
    assert s.asignatura == "CÍVICA Y ACOMPAÑAMIENTO INTEGRAL"
    assert s.aporte == 1 and s.curso == "10" and s.etapa.startswith("EDUCACIÓN")
    arpi = s.filas[0]
    assert arpi.alumno == "ABAD MESA, XAVIER EMILIO" and arpi.grupo == "A" and arpi.nota == 8.5
    assert [i["valor"] for i in arpi.insumos] == [7, 10]
    ordonez = next(r for r in s.filas if r.alumno.startswith("NUÑEZ"))
    assert [i["valor"] for i in ordonez.insumos] == [7, 5]


def test_pdf_multihoja_nombres_partidos_y_comportamental(tmp_path):
    """Reproduce el export real: varias hojas, nombres en dos líneas, hoja COMPORTAMENTAL sin In1..In7."""
    from scripts.make_sample_pdf import build_multi

    pdf = tmp_path / "multi.pdf"
    build_multi(str(pdf), [
        {"rows": [("ABAD MESA, XAVIER EMILIO", 8.5, [7, 10], "A"),
                  ("CASTELLANOS VELEZ, DAMIAN|FRANCESCO", 9.5, [9, 10], "B"),
                  ("CORDERO FUENTES, LUCIA DANIELA", 6, [5, 7], "B")]},
        {"rows": [("ABAD MESA, XAVIER EMILIO", 5, [5], "A")], "asignatura": ("MATEMÁTICA",),
         "profesor": "JORGE PAZ, JORGE PAZ"},
        {"rows": [("ABAD MESA, XAVIER EMILIO", 7, [1, 1, 10], "A")], "asignatura": ("COMPORTAMENTAL",),
         "cols": ["Grupo", "Nota"] + [f"C{i}" for i in range(1, 10)]},
    ])
    r = parse_pdf(pdf.read_bytes())
    assert [h.asignatura for h in r.hojas] == ["CÍVICA Y ACOMPAÑAMIENTO INTEGRAL", "MATEMÁTICA", "COMPORTAMENTAL"]
    civica, mate, comp = r.hojas
    assert [f.alumno for f in civica.filas] == [
        "ABAD MESA, XAVIER EMILIO", "CASTELLANOS VELEZ, DAMIAN FRANCESCO", "CORDERO FUENTES, LUCIA DANIELA"
    ]
    castillo = civica.filas[1]
    assert castillo.grupo == "B" and castillo.nota == 9.5 and [i["valor"] for i in castillo.insumos] == [9, 10]
    assert [i["valor"] for i in civica.filas[2].insumos] == [5, 7]
    assert mate.profesor == "JORGE PAZ" and mate.filas[0].insumos == [{"n": 1, "valor": 5.0}]
    assert comp.omitida and not comp.filas and len(r.validas) == 2


REAL_PDF = os.environ.get("SAT_REAL_PDF")


@pytest.mark.skipif(not REAL_PDF or not Path(REAL_PDF).exists(), reason="defina SAT_REAL_PDF con un export real")
def test_pdf_real_export():
    """Regresión contra un export real (no se versiona por contener datos de alumnos)."""
    r = parse_pdf(Path(REAL_PDF).read_bytes())
    filas = [f for h in r.validas for f in h.filas]
    assert filas and all(f.grupo for f in filas) and all("," in f.alumno for f in filas)
    assert all(h.asignatura and h.aporte for h in r.validas)


def test_pdf_invalido():
    with pytest.raises(PdfFormatError):
        parse_pdf(b"%PDF-1.4 basura")


def test_header_asignatura_dos_lineas():
    h = parse_header(
        "PROFESOR: JUAN PEREZ\nASIGNATURA: LENGUA Y EVALUACIÓN: APORTE 3\nLITERATURA\nETAPA: BACHILLERATO CURSO: 2"
    )
    assert h["asignatura"] == "LENGUA Y LITERATURA" and h["evaluacion"] == "APORTE 3" and h["curso"] == "2"


def test_parse_curso():
    c = parse_curso("EDUCACI�N GENERAL B�SICA B�sica Superior 10 I ")
    assert c["etapa"] == "EDUCACIÓN GENERAL BÁSICA" and c["grado"] == "10" and c["paralelo"] == "I"
    b = parse_curso("BACHILLERATO Ciencias 2 BGUC F1 ")
    assert b["etapa"] == "BACHILLERATO" and b["grado"] == "2" and b["paralelo"] == "BGUC F1"


def test_matcher_tildes_y_comodin():
    students = [
        {"_id": 1, "nombreNormalizado": name_key("NU�EZ", "FARIAS", "DANIEL FERNANDO"), "curso": parse_curso("EDUCACIÓN GENERAL BÁSICA Básica Superior 10 A")},
        {"_id": 2, "nombreNormalizado": name_key("ABAD", "MESA", "XAVIER EMILIO"), "curso": parse_curso("EDUCACIÓN GENERAL BÁSICA Básica Superior 10 A")},
    ]
    m = Matcher(students)
    assert m.match("NUÑEZ FARIAS, DANIEL FERNANDO", "EDUCACIÓN GENERAL BÁSICA", "10", "A")["student"]["_id"] == 1
    assert m.match("ABAD MESA,  XAVIER  EMILIO", "EDUCACIÓN GENERAL BÁSICA", "10", "A")["student"]["_id"] == 2
    assert m.match("PEREZ PEREZ, JUAN", "EDUCACIÓN GENERAL BÁSICA", "10", "A")["student"] is None


def test_clasificador_esfero_negro_no_valido():
    pipe, metrics = train(*load_seed())
    assert metrics["accuracy"] >= 0.8
    assert pipe.predict_proba(["Le puse 6 por usar esfero negro en vez de azul"])[0][1] < 0.5
    assert pipe.predict_proba(["Dejó la mitad de la prueba sin contestar, no domina el tema"])[0][1] > 0.5


def test_reglas_y_anonimizacion():
    assert rule_score("usó esfero negro")[0] == 0
    assert rule_score("no entregó el deber")[0] == 1
    assert "[nombre]" in anonymize("El alumno ABAD MESA no entregó")


def test_header_bachillerato_asignatura_tres_lineas_y_tres_decimales():
    h = parse_header(
        "PROFESOR: JUAN PABLO PALACIOS VARGAS, XAVIER MAURICIO PALACIOS PALACIOS\n"
        "ASIGNATURA: MOD. INSTALACIONES DE SERVICIOS EVALUACIÓN: APORTE 1\n"
        "ESPECIALES EN EDIFICIOS(SISTEMAS\nMICROCONTROLADOS EYA\nETAPA: BACHILLERATO CURSO: 3\nAlumnos Grupo Nota In1"
    )
    assert h["asignatura"] == "MOD. INSTALACIONES DE SERVICIOS ESPECIALES EN EDIFICIOS(SISTEMAS MICROCONTROLADOS EYA"
    assert h["profesor"] == "JUAN PABLO PALACIOS VARGAS, XAVIER MAURICIO PALACIOS PALACIOS"  # dos docentes distintos se conservan
    assert h["etapa"] == "BACHILLERATO" and h["curso"] == "3"
    from app.services.pdf_parser import _num
    assert _num("8.501") == 8.501 and _num("9,125") == 9.125


def test_matcher_paralelo_bachillerato():
    students = [
        {"_id": 1, "nombreNormalizado": name_key("PEREZ", "LOPEZ", "ANA"), "curso": parse_curso("BACHILLERATO Ciencias 2 BGUC F1 ")},
        {"_id": 2, "nombreNormalizado": name_key("PEREZ", "LOPEZ", "ANA"), "curso": parse_curso("BACHILLERATO Técnico 2 MI B ")},
    ]
    m = Matcher(students)
    assert m.match("PEREZ LOPEZ, ANA", "BACHILLERATO", "2", "F1")["student"]["_id"] == 1
    assert m.match("PEREZ LOPEZ, ANA", "BACHILLERATO", "2", "B")["student"]["_id"] == 2


def test_subject_key():
    from app.core.text import subject_key as k

    assert k("Mod. Soldadura") == k("Mod Soldadura") == "MOD SOLDADURA"
    assert k("MOD.DIBUJO TECNICO APLICADO") == k("MOD. DIBUJO TÉCNICO APLICADO")
    assert k("MOD. PRACTICO / EXPERIMENTAL") == k("MOD. PRÁCTICO EXPERIMENTAL")
    assert k("MOD. ELECTROTECNIA") != k("MOD. ELECTROTECNIA (SISTEMAS DE ENERGIA ELECTRICA)")
    assert k("DIBUJO TÉCNICO APLICADO") != k("MOD. DIBUJO TÉCNICO APLICADO")


def test_nombre_del_profesor_nunca_es_alumno():
    from app.services.pdf_parser import ParsedSheet, Row, _sin_datos_de_encabezado

    hoja = ParsedSheet(profesor="DANIELA MARIA BENITEZ TORRES", asignatura="COMPORTAMENTAL", evaluacion="APORTE 1", etapa="EGB", curso="8", paginas=[1, 1])
    rows = [
        Row(alumno="BENITEZ TORRES, DANIELA MARIA", grupo="A", nota=8, insumos=[], rp=None),
        Row(alumno="PROFESOR: X, Y", grupo="", nota=None, insumos=[], rp=None),
        Row(alumno="BENITEZ PEREZ, DANIELA MARIA", grupo="A", nota=8, insumos=[], rp=None),
    ]
    warns: list[str] = []
    assert [r.alumno for r in _sin_datos_de_encabezado(rows, hoja, warns)] == ["BENITEZ PEREZ, DANIELA MARIA"]
    assert len(warns) == 2
