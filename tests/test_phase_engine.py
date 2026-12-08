from app.domain.phase_engine import Insumo, compute_phase, trimestre_de_aporte
from app.domain.phase_rules import ANUAL, MEDIO_ANIO


def test_sin_bajos_fase_0():
    r = compute_phase([Insumo(1, 1, 7), Insumo(1, 2, 10)])
    assert r.fase == 0 and r.triggers == []


def test_un_insumo_bajo_fase_1():
    r = compute_phase([Insumo(1, 1, 6), Insumo(1, 2, 10)])
    assert r.fase == 1


def test_acumula_entre_aportes():
    # Ejemplo del requerimiento: 0 en un aporte y 5 en otro -> Fase 2
    r = compute_phase([Insumo(1, 1, 0), Insumo(1, 2, 9), Insumo(2, 1, 8), Insumo(2, 2, 5)])
    assert r.fase == 2
    assert [(t.aporte, t.insumo, t.fase) for t in r.triggers] == [(1, 1, 1), (2, 2, 2)]


def test_siete_no_es_bajo():
    assert compute_phase([Insumo(1, 1, 7.0)]).fase == 0
    assert compute_phase([Insumo(1, 1, 6.99)]).fase == 1


def test_insumo_excluido_por_evidencia_no_cuenta():
    r = compute_phase([Insumo(1, 1, 6), Insumo(1, 2, 5)], excluded={(1, 1)})
    assert r.fase == 1 and len(r.excluidos) == 1


def test_tope_anual_6_y_medio_anio_5():
    ins = [Insumo(a, n, 3) for a in range(1, 5) for n in range(1, 3)]  # 8 bajos
    assert compute_phase(ins, "ANUAL").fase == 6
    assert compute_phase(ins, "MEDIO_ANIO").fase == 5


def test_orden_cronologico_independiente_del_input():
    r = compute_phase([Insumo(3, 1, 4), Insumo(1, 2, 5)])
    assert r.triggers[0].aporte == 1


def test_trimestres():
    assert [trimestre_de_aporte(a) for a in range(1, 7)] == [1, 1, 2, 2, 3, 3]
    assert trimestre_de_aporte(2, "MEDIO_ANIO") is None


def test_checklists_completos():
    assert set(ANUAL) == {1, 2, 3, 4, 5, 6}
    assert set(MEDIO_ANIO) == {1, 2, 3, 4, 5}
    # Fase 2 anual exige convocatoria (13), carta compromiso (14) y registro de atención (21)
    anexos = {i["anexo"] for i in ANUAL[2]}
    assert {"13", "14", "21"} <= anexos
    # Medio año: la carta compromiso ya va en fase 1
    assert any(i["anexo"] == "14" for i in MEDIO_ANIO[1])
    for tabla in (ANUAL, MEDIO_ANIO):
        for items in tabla.values():
            keys = [i["key"] for i in items]
            assert len(keys) == len(set(keys))
