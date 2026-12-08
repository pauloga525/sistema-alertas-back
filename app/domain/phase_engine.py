"""Motor puro (sin BD) de cálculo de fases de la Alerta Temprana.

Regla: cada insumo < umbral (7,00) que cuente para fase avanza una fase, acumulando en el año
por asignatura, en orden cronológico (aporte -> número de insumo). El RP (refuerzo pedagógico)
nunca cuenta. Un insumo cuya evidencia fue declarada "no válida" por un rol no cuenta.
"""

from dataclasses import dataclass, field

from .phase_rules import MAX_FASE


@dataclass(frozen=True)
class Insumo:
    aporte: int
    numero: int
    valor: float


@dataclass
class Trigger:
    aporte: int
    insumo: int
    valor: float
    fase: int


@dataclass
class PhaseResult:
    fase: int
    total_bajos: int
    triggers: list[Trigger] = field(default_factory=list)
    excluidos: list[Insumo] = field(default_factory=list)


def compute_phase(
    insumos: list[Insumo],
    tipo: str = "ANUAL",
    excluded: set[tuple[int, int]] | None = None,
    threshold: float = 7.0,
) -> PhaseResult:
    """`excluded` = {(aporte, numero)} de insumos que un rol declaró no válidos para fase."""
    excluded = excluded or set()
    max_fase = MAX_FASE[tipo]
    ordered = sorted(insumos, key=lambda i: (i.aporte, i.numero))
    triggers: list[Trigger] = []
    excluidos: list[Insumo] = []
    for ins in ordered:
        if ins.valor is None or ins.valor >= threshold:
            continue
        if (ins.aporte, ins.numero) in excluded:
            excluidos.append(ins)
            continue
        triggers.append(Trigger(ins.aporte, ins.numero, ins.valor, min(len(triggers) + 1, max_fase)))
    return PhaseResult(fase=min(len(triggers), max_fase), total_bajos=len(triggers), triggers=triggers, excluidos=excluidos)


def trimestre_de_aporte(aporte: int, tipo: str = "ANUAL") -> int | None:
    if tipo != "ANUAL":
        return None
    return (aporte + 1) // 2
