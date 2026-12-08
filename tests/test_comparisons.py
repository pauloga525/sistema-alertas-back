from app.domain.comparisons import evolucion_asignatura, fase_al_aporte, promedio, resumen_anio, tendencia


def g(aporte, nota, *valores):
    return {"aporte": aporte, "nota": nota, "insumos": [{"n": i + 1, "valor": v} for i, v in enumerate(valores)]}


def test_tendencia_y_promedio():
    assert tendencia(6.0, 7.5) == "mejora"
    assert tendencia(8.0, 6.0) == "empeora"
    assert tendencia(7.0, 7.02) == "igual"
    assert tendencia(None, 7) is None
    # menos insumos bajos es mejor
    assert tendencia(3, 1, mayor_es_mejor=False) == "mejora"
    assert promedio([7, None, 9]) == 8.0 and promedio([]) is None


def test_fase_al_cierre_de_cada_aporte():
    trig = [{"aporte": 1, "fase": 1}, {"aporte": 2, "fase": 2}, {"aporte": 2, "fase": 3}]
    assert [fase_al_aporte(trig, a) for a in (1, 2, 3)] == [1, 3, 3]


def test_evolucion_anual_por_aporte_y_trimestre():
    grades = [g(1, 6.0, 5, 8), g(2, 8.0, 9, 9), g(3, 5.0, 4, 6, 9)]
    trig = [{"aporte": 1, "fase": 1}, {"aporte": 3, "fase": 2}, {"aporte": 3, "fase": 3}]
    e = evolucion_asignatura("ANUAL", grades, trig, {2: 1}, 7.0)
    a = {x["aporte"]: x for x in e["aportes"]}
    assert len(e["aportes"]) == 6 and not a[4]["cargado"]
    assert a[1]["bajos"] == 1 and a[1]["tendencia"] is None
    assert a[2]["tendencia"] == "mejora" and a[2]["delta"] == 2.0 and a[2]["versiones"] == 1
    assert a[3]["tendencia"] == "empeora" and a[3]["bajos"] == 2 and a[3]["fase"] == 3
    t = {x["trimestre"]: x for x in e["trimestres"]}
    assert t[1]["promedioAportes"] == 7.0 and t[1]["completo"] and t[1]["bajos"] == 1
    assert t[2]["promedioAportes"] == 5.0 and not t[2]["completo"] and t[2]["tendencia"] == "empeora"
    assert t[3]["cargados"] == 0
    assert e["anual"] == {"promedioAportes": 6.33, "bajos": 3, "fase": 3, "aportesCargados": 3}


def test_medio_anio_sin_trimestres():
    e = evolucion_asignatura("MEDIO_ANIO", [g(1, 7.0, 7)], [], {}, 7.0)
    assert len(e["aportes"]) == 3 and e["trimestres"] == []


def test_resumen_anio():
    a = [{"anual": {"promedioAportes": 6.0, "bajos": 2, "fase": 2}}, {"anual": {"promedioAportes": 8.0, "bajos": 0, "fase": 0}}]
    r = resumen_anio(a, 7.0)
    assert r == {"promedioAportes": 7.0, "bajos": 2, "faseMax": 2, "asignaturasBajoUmbral": 1, "asignaturas": 2}
