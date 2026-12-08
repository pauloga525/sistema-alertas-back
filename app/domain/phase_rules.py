"""Checklist de acciones por fase, tomado del instructivo de Alerta Temprana de Bajos Resultados (ATBR).

Cada ítem es lo que un rol (DPEI / Vicerrectorado / DECE / Admin) debe confirmar manualmente.
`obligatorio=False` -> ítem condicional (solo si ocurre la situación); no bloquea que la fase quede completa.
ADMIN puede sobrescribir estas tablas desde la colección `phase_rules` (ver services/rules_service.py).
"""

from typing import TypedDict


class Item(TypedDict):
    key: str
    actor: str
    descripcion: str
    anexo: str
    obligatorio: bool


def _i(key: str, actor: str, descripcion: str, anexo: str = "", obligatorio: bool = True) -> Item:
    return {"key": key, "actor": actor, "descripcion": descripcion, "anexo": anexo, "obligatorio": obligatorio}


INCIDENCIA = "Registró Incidencia Extraordinaria dirigida a Tutor/Animador y PPFF"
NOTIF_DECE = "Notificó al DECE vía mensajería Esemtia"

ANUAL: dict[int, list[Item]] = {
    1: [
        _i("incidencia", "Docente", INCIDENCIA, "20"),
    ],
    2: [
        _i("incidencia", "Docente", INCIDENCIA, "20"),
        _i("convocatoria_ppff", "Docente", "Convocó a PPFF vía mensajería Esemtia", "13"),
        _i(
            "carta_compromiso",
            "Docente / PPFF",
            "PPFF firmó Carta Compromiso con obligación de cumplir el Refuerzo Pedagógico y se entregó en DPEI",
            "14",
        ),
        _i("registro_atencion", "Docente / PPFF", "Firma del Registro de atención a padres de familia", "21"),
        _i(
            "reconvocatoria",
            "Docente",
            "PPFF no asistió: segunda convocatoria extraordinaria (24 h laborables) con copia al DECE; "
            "si reincide, derivación al DECE con ficha de Derivación Interna indicando convocatorias previas",
            "13 / 4",
            obligatorio=False,
        ),
        _i(
            "refuerzo_no_presentado",
            "Docente",
            "Estudiante no presentó el Refuerzo Pedagógico: incidencia con texto oficial, informe (Anexo 8) "
            "socializado con PPFF, firma de recepción y copia al DECE",
            "20 / 8",
            obligatorio=False,
        ),
    ],
    3: [
        _i("incidencia", "Docente", INCIDENCIA, "20.b"),
        _i("derivacion_dece", "Docente", "Derivación al DECE con ficha de Derivación Interna", "4"),
        _i(
            "registro_asistencia",
            "Docente",
            "Entregó al DECE el registro de asistencia una vez finalizada la hora de tutoría individual",
            "15",
        ),
        _i("agenda_tutoria", "DECE", "Agendó la tutoría en el sistema (se notifica al docente)"),
        _i(
            "intervencion_dece",
            "DECE",
            "Intervención con PPFF / alumno y firma de acuerdos y compromisos (Refuerzo Pedagógico y: "
            "riesgo psicosocial → atención psicosocial / derivación externa; falta de apoyo en casa → "
            "compromiso PPFF; evaluación psicopedagógica → compromiso + ficha de derivación externa con fecha de entrega)",
            "6 / 16",
        ),
    ],
    4: [
        _i("incidencia", "Docente", INCIDENCIA, "20"),
        _i("notificacion_dece", "Docente", NOTIF_DECE, "17"),
        _i(
            "intervencion_dece",
            "DECE",
            "Intervención con PPFF / alumno y firma de acuerdos (incumplimiento psicosocial → evaluación "
            "psicopedagógica; incumplimiento de evaluación o sin mejora → informe a Vicerrectorado)",
            "6 / 18",
        ),
        _i(
            "carta_institucional",
            "Vicerrectorado",
            "Carta compromiso institucional con PPFF: último plazo de entrega de Evaluación Psicopedagógica",
            "19",
        ),
    ],
    5: [
        _i("incidencia", "Docente", INCIDENCIA, "20"),
        _i("notificacion_dece", "Docente", NOTIF_DECE),
        _i(
            "intervencion_dece",
            "DECE",
            "Intervención con PPFF / alumno, firma de compromiso de Refuerzo Pedagógico e informe a Vicerrectorado",
        ),
        _i(
            "informe_negligencia",
            "Vicerrectorado",
            "Informe por presunta negligencia junto con DECE (en caso de no presentación de informe)",
        ),
        _i("denuncia", "Rector", "Denuncia por presunta negligencia"),
    ],
    6: [
        _i("incidencia", "Docente", INCIDENCIA, "20"),
        _i("notificacion_dece", "Docente", NOTIF_DECE),
        _i(
            "intervencion_dece",
            "DECE",
            "Intervención con PPFF / alumno para identificar dificultades, compromiso de refuerzo e informe a Vicerrectorado",
        ),
        _i("informe_alcances", "Vicerrectorado", "Informe de alcances a la denuncia de negligencia"),
        _i("envio_alcances", "Rector", "Envío de alcances"),
        _i("repitencia", "Vicerrectorado", "Proceso de repitencia de año", obligatorio=False),
    ],
}

MEDIO_ANIO: dict[int, list[Item]] = {
    1: [
        _i("incidencia", "Docente", INCIDENCIA, "20"),
        _i("convocatoria_ppff", "Docente", "Convocó a PPFF vía mensajería Esemtia", "13"),
        _i(
            "carta_compromiso",
            "Docente / PPFF",
            "PPFF firmó Carta Compromiso con obligación de cumplir el Refuerzo Pedagógico y se entregó en DPEI",
            "14",
        ),
        _i("registro_atencion", "Docente / PPFF", "Firma del Registro de atención a padres de familia", "21"),
        _i(
            "reconvocatoria",
            "Docente",
            "PPFF no asistió: segunda convocatoria extraordinaria (24 h laborables) con copia al DECE; si reincide, derivación al DECE",
            "13 / 4",
            obligatorio=False,
        ),
    ],
    2: [
        _i("incidencia", "Docente", INCIDENCIA, "20"),
        _i(
            "derivacion_dece",
            "Docente",
            "Derivación al DECE con ficha de Derivación Interna, especificando el horario de tutoría individual",
            "4",
        ),
        _i(
            "registro_asistencia",
            "Docente",
            "Entregó al DECE el registro de asistencia una vez finalizada la hora de tutoría individual",
            "15",
        ),
        _i(
            "intervencion_dece",
            "DECE",
            "Intervención con PPFF / alumno y firma de acuerdos y compromisos (riesgo psicosocial / falta de apoyo "
            "en casa / evaluación psicopedagógica)",
            "6 / 16",
        ),
    ],
    3: [
        _i("incidencia", "Docente", INCIDENCIA, "20"),
        _i("notificacion_dece", "Docente", NOTIF_DECE, "17"),
        _i("intervencion_dece", "DECE", "Intervención con PPFF / alumno y firma de acuerdos", "6 / 18"),
        _i(
            "carta_institucional",
            "Vicerrectorado",
            "Carta compromiso institucional con PPFF: último plazo de entrega de Evaluación Psicopedagógica",
            "19",
        ),
    ],
    4: [
        _i("incidencia", "Docente", INCIDENCIA, "20"),
        _i("notificacion_dece", "Docente", NOTIF_DECE),
        _i("intervencion_dece", "DECE", "Intervención con PPFF / alumno e informe a Vicerrectorado"),
        _i("informe_negligencia", "Vicerrectorado", "Informe por presunta negligencia junto con DECE"),
        _i("denuncia", "Rector", "Denuncia por presunta negligencia"),
    ],
    5: [
        _i("incidencia", "Docente", INCIDENCIA, "20"),
        _i("notificacion_dece", "Docente", NOTIF_DECE),
        _i("intervencion_dece", "DECE", "Intervención, compromiso de refuerzo e informe a Vicerrectorado"),
        _i("informe_alcances", "Vicerrectorado", "Informe de alcances a la denuncia de negligencia"),
        _i("envio_alcances", "Rector", "Envío de alcances"),
        _i("repitencia", "Vicerrectorado", "Proceso de repitencia de año", obligatorio=False),
    ],
}

# Cierre de asignatura de medio año (tras la junta del aporte 3) con promedio < 7
CIERRE_MEDIO_ANIO: list[Item] = [
    _i("refuerzo_22", "Vicerrectorado / Docente", "Refuerzo Pedagógico preventivo previo al supletorio", "22"),
    _i(
        "informe_refuerzo",
        "Docente",
        "Si el refuerzo < 7: informe de Refuerzo Pedagógico socializado con PPFF y recibido entregado en DPEI",
        "8",
        obligatorio=False,
    ),
]

TIPOS = {"ANUAL": ANUAL, "MEDIO_ANIO": MEDIO_ANIO}
MAX_FASE = {"ANUAL": 6, "MEDIO_ANIO": 5}


def default_rules() -> dict:
    return {
        "ANUAL": {str(k): v for k, v in ANUAL.items()},
        "MEDIO_ANIO": {str(k): v for k, v in MEDIO_ANIO.items()},
    }
