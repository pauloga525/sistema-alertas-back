"""Comparaciones entre aportes, trimestres y años lectivos (funciones puras, sin BD).

- Asignatura ANUAL: 6 aportes; trimestre = 2 aportes (T1 = A1+A2, T2 = A3+A4, T3 = A5+A6).
- Asignatura de MEDIO AÑO: 3 aportes, sin trimestres.
- "promedioAportes" es el promedio de las notas de aporte cargadas. NO es la nota trimestral oficial:
  esa requiere el examen/proyecto trimestral, que todavía no se carga en el sistema.
"""

from collections.abc import Iterable

TOLERANCIA = 0.05  # diferencias menores se consideran "igual"


def aportes_de(tipo: str) -> list[int]:
    return [1, 2, 3] if tipo == "MEDIO_ANIO" else [1, 2, 3, 4, 5, 6]


def trimestres_de(tipo: str) -> list[int]:
    return [] if tipo == "MEDIO_ANIO" else [1, 2, 3]


def aportes_del_trimestre(t: int) -> tuple[int, int]:
    return (2 * t - 1, 2 * t)


def promedio(valores: Iterable[float | None]) -> float | None:
    v = [float(x) for x in valores if x is not None]
    return round(sum(v) / len(v), 2) if v else None


def tendencia(anterior: float | None, actual: float | None, mayor_es_mejor: bool = True) -> str | None:
    """'mejora' | 'empeora' | 'igual'; None si falta alguno de los dos valores."""
    if anterior is None or actual is None:
        return None
    d = actual - anterior
    if abs(d) < TOLERANCIA:
        return "igual"
    return "mejora" if (d > 0) == mayor_es_mejor else "empeora"


def delta(anterior: float | None, actual: float | None) -> float | None:
    return None if anterior is None or actual is None else round(actual - anterior, 2)


def bajos(insumos: list[dict], umbral: float) -> list[dict]:
    return [i for i in insumos or [] if i.get("valor") is not None and float(i["valor"]) < umbral]


def fase_al_aporte(triggers: list[dict], aporte: int) -> int:
    """Fase alcanzada al cierre de un aporte, según los disparadores guardados en la alerta."""
    return max((t["fase"] for t in triggers if t["aporte"] <= aporte), default=0)


def evolucion_asignatura(tipo: str, grades: list[dict], triggers: list[dict], versiones: dict[int, int], umbral: float) -> dict:
    """Serie por aporte + resumen por trimestre + resumen anual de una asignatura de un alumno."""
    por_aporte = {g["aporte"]: g for g in grades}
    aportes = []
    prev_nota = None
    prev_bajos = None
    for ap in aportes_de(tipo):
        g = por_aporte.get(ap)
        if g is None:
            aportes.append({"aporte": ap, "cargado": False})
            continue
        b = bajos(g.get("insumos", []), umbral)
        nota = g.get("nota")
        aportes.append(
            {
                "aporte": ap,
                "cargado": True,
                "nota": nota,
                "bajos": len(b),
                "insumosBajos": [{"n": i["n"], "valor": i["valor"]} for i in b],
                "rp": g.get("rp"),
                "profesor": g.get("profesor"),
                "fase": fase_al_aporte(triggers, ap),
                "delta": delta(prev_nota, nota),
                "tendencia": tendencia(prev_nota, nota),
                "tendenciaBajos": tendencia(prev_bajos, len(b), mayor_es_mejor=False),
                "versiones": versiones.get(ap, 0),
            }
        )
        prev_nota = nota if nota is not None else prev_nota
        prev_bajos = len(b)

    trimestres = []
    prev = None
    for t in trimestres_de(tipo):
        a1, a2 = aportes_del_trimestre(t)
        gs = [por_aporte[a] for a in (a1, a2) if a in por_aporte]
        if not gs:
            trimestres.append({"trimestre": t, "cargados": 0})
            continue
        prom = promedio(g.get("nota") for g in gs)
        trimestres.append(
            {
                "trimestre": t,
                "cargados": len(gs),
                "completo": len(gs) == 2,
                "promedioAportes": prom,
                "bajos": sum(len(bajos(g.get("insumos", []), umbral)) for g in gs),
                "fase": fase_al_aporte(triggers, max(g["aporte"] for g in gs)),
                "delta": delta(prev, prom),
                "tendencia": tendencia(prev, prom),
            }
        )
        prev = prom if prom is not None else prev

    return {
        "aportes": aportes,
        "trimestres": trimestres,
        "anual": {
            "promedioAportes": promedio(g.get("nota") for g in grades),
            "bajos": sum(len(bajos(g.get("insumos", []), umbral)) for g in grades),
            "fase": fase_al_aporte(triggers, 99),
            "aportesCargados": len(grades),
        },
    }


def resumen_anio(asignaturas: list[dict], umbral: float) -> dict:
    """Resumen de un año lectivo a partir de las asignaturas ya evolucionadas."""
    proms = [a["anual"]["promedioAportes"] for a in asignaturas]
    return {
        "promedioAportes": promedio(proms),
        "bajos": sum(a["anual"]["bajos"] for a in asignaturas),
        "faseMax": max((a["anual"]["fase"] for a in asignaturas), default=0),
        "asignaturasBajoUmbral": sum(1 for p in proms if p is not None and p < umbral),
        "asignaturas": len(asignaturas),
    }
