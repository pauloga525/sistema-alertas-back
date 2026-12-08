"""Empareja los nombres del PDF con los alumnos de la BD.

Orden: 1) exacto dentro del curso, 2) exacto global, 3) difuso (rapidfuzz) dentro del curso, 4) difuso global.
'?' en el nombre de la BD actúa como comodín de un carácter (caracteres dañados del Excel).
"""

import re

from rapidfuzz import fuzz, process

from app.core.text import normalize

FUZZY_MIN = 90


def _wild_eq(db_key: str, pdf_key: str) -> bool:
    if "?" not in db_key:
        return db_key == pdf_key
    return re.fullmatch(re.escape(db_key).replace(r"\?", "."), pdf_key) is not None


def _course_filter(students: list[dict], etapa: str, curso: str, grupo: str) -> list[dict]:
    etapa_n = normalize(etapa)
    out = []
    for s in students:
        c = s.get("curso", {})
        if curso and c.get("grado") != str(curso).strip():
            continue
        if etapa_n and normalize(c.get("etapa")) and normalize(c.get("etapa")) != etapa_n:
            continue
        if grupo:
            par = normalize(c.get("paralelo"))
            g = normalize(grupo)
            if par != g and not par.endswith(" " + g):
                continue
        out.append(s)
    return out


class Matcher:
    def __init__(self, students: list[dict]):
        self.students = students
        self.by_key: dict[str, list[dict]] = {}
        for s in students:
            self.by_key.setdefault(s["nombreNormalizado"], []).append(s)

        self._course_cache: dict[tuple[str, str, str], list[dict]] = {}

    def _in_course(self, etapa: str, curso: str, grupo: str) -> list[dict]:
        k = (etapa or "", str(curso or ""), grupo or "")
        if k not in self._course_cache:
            self._course_cache[k] = _course_filter(self.students, *k)
        return self._course_cache[k]

    def match(self, alumno: str, etapa: str, curso: str, grupo: str) -> dict:
        key = normalize(alumno)
        in_course = self._in_course(etapa, curso, grupo)
        exact = [s for s in in_course if _wild_eq(s["nombreNormalizado"], key)]
        if len(exact) == 1:
            return {"student": exact[0], "metodo": "exacto", "score": 100}
        glob = self.by_key.get(key, [])
        if len(glob) == 1:
            return {"student": glob[0], "metodo": "exacto-otro-curso", "score": 100}
        for pool, metodo in ((in_course, "difuso"), (self.students, "difuso-global")):
            if not pool:
                continue
            choices = {i: s["nombreNormalizado"] for i, s in enumerate(pool)}
            best = process.extractOne(key, choices, scorer=fuzz.token_sort_ratio, score_cutoff=FUZZY_MIN)
            if best:
                return {"student": pool[best[2]], "metodo": metodo, "score": round(best[1], 1)}
        return {"student": None, "metodo": "sin-coincidencia", "score": 0}
