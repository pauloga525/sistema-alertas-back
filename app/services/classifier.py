"""Clasificador LOCAL de evidencia (scikit-learn): ¿el insumo bajo es académicamente válido para fase?

valido=1 -> el bajo resultado refleja aprendizaje (no entregó, no domina...) -> SÍ cuenta para fase.
valido=0 -> motivo de forma/presentación/conducta ajena al aprendizaje (esfero negro, margen...) -> NO cuenta.

Pipeline: TF-IDF palabras (1-2) + TF-IDF caracteres (3-5) -> Regresión logística balanceada.
Arranca con ml/seed_dataset.csv y se reentrena con las decisiones humanas guardadas en `low_insumos`.
El texto se anonimiza (se eliminan nombres en mayúscula y correos) antes de guardarse/usarse.
"""

import csv
import re
from datetime import UTC, datetime
from pathlib import Path

import joblib
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, confusion_matrix, f1_score
from sklearn.model_selection import StratifiedKFold, cross_val_predict
from sklearn.pipeline import FeatureUnion, Pipeline

from app.core.config import BASE_DIR, get_settings
from app.core.db import db
from app.core.text import strip_accents

SEED = BASE_DIR / "ml" / "seed_dataset.csv"

# Respaldo por reglas cuando el modelo duda
RULES_NO_VALIDO = [
    "esfero", "lapiz", "tinta", "color", "margen", "portada", "forr", "membrete", "caligrafia", "letra",
    "uniforme", "cabello", "corrector", "tachon", "regla", "folder", "carpeta", "formato", "hoja", "firma",
    "chicle", "celular", "permiso", "papeleria", "grapad", "anillado", "logo", "sello", "mandil",
]
RULES_VALIDO = [
    "no entrego", "no present", "no resolv", "no domina", "no comprende", "incomplet", "incorrect", "error",
    "no realiz", "no alcanza", "no cumple", "en blanco", "plagi", "copi", "no sabe", "dificultad", "deficiente",
    "no respond", "desconoc", "no sustent", "no logra", "falto a la evaluacion",
]


def preprocess(text: str) -> str:
    t = strip_accents(text or "").lower()
    t = re.sub(r"\S+@\S+", " ", t)
    t = re.sub(r"\d+([.,]\d+)?", " NUM ", t)
    return re.sub(r"\s+", " ", t).strip()


def anonymize(text: str) -> str:
    """Quita correos y secuencias de 2+ palabras en MAYÚSCULAS (nombres de la plantilla)."""
    t = re.sub(r"\S+@\S+", "[correo]", text or "")
    t = re.sub(r"\b(?:[A-ZÁÉÍÓÚÑ]{2,}\s+){1,}[A-ZÁÉÍÓÚÑ]{2,}\b", "[nombre]", t)
    return t.strip()


def build_pipeline() -> Pipeline:
    feats = FeatureUnion(
        [
            ("word", TfidfVectorizer(preprocessor=preprocess, ngram_range=(1, 2), min_df=1, sublinear_tf=True)),
            ("char", TfidfVectorizer(preprocessor=preprocess, analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True)),
        ]
    )
    return Pipeline([("feats", feats), ("clf", LogisticRegression(C=4.0, class_weight="balanced", max_iter=2000))])


def load_seed() -> tuple[list[str], list[int]]:
    with open(SEED, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    return [r["texto"] for r in rows], [int(r["valido"]) for r in rows]


def rule_score(text: str) -> tuple[int | None, list[str]]:
    t = preprocess(text)
    neg = [k for k in RULES_NO_VALIDO if k in t]
    pos = [k for k in RULES_VALIDO if k in t]
    if pos and not neg:
        return 1, pos
    if neg and not pos:
        return 0, neg
    if pos and neg:
        return 1, pos + neg  # si hay causa académica, prevalece
    return None, []


def train(texts: list[str], labels: list[int]) -> tuple[Pipeline, dict]:
    y = np.array(labels)
    pipe = build_pipeline()
    metrics: dict = {"n": int(len(y)), "positivos": int(y.sum()), "negativos": int(len(y) - y.sum())}
    min_class = int(min(y.sum(), len(y) - y.sum()))
    if min_class >= 3:
        k = min(5, min_class)
        pred = cross_val_predict(build_pipeline(), texts, y, cv=StratifiedKFold(k, shuffle=True, random_state=42))
        metrics.update(
            {
                "accuracy": round(float(accuracy_score(y, pred)), 3),
                "f1": round(float(f1_score(y, pred)), 3),
                "matrizConfusion": confusion_matrix(y, pred, labels=[0, 1]).tolist(),
                "cvFolds": k,
            }
        )
    pipe.fit(texts, y)
    return pipe, metrics


class EvidenceClassifier:
    def __init__(self):
        self._pipe: Pipeline | None = None
        self._version: str | None = None

    @property
    def version(self) -> str | None:
        return self._version

    async def _ensure(self) -> None:
        active = await db().ml_models.find_one({"activo": True})
        if active and active["version"] == self._version and self._pipe is not None:
            return
        if active and Path(active["ruta"]).exists():
            self._pipe = joblib.load(active["ruta"])
            self._version = active["version"]
            return
        await self.retrain(user_email="sistema", include_decisions=False)

    async def retrain(self, user_email: str, include_decisions: bool = True) -> dict:
        texts, labels = load_seed()
        n_seed = len(texts)
        if include_decisions:
            async for li in db().low_insumos.find({"decision": {"$ne": None}, "evidencia": {"$ne": ""}}):
                texts.append(li["evidencia"])
                labels.append(1 if li["decision"]["valido"] else 0)
        pipe, metrics = train(texts, labels)
        version = datetime.now(UTC).strftime("v%Y%m%d-%H%M%S")
        path = get_settings().models_dir / f"evidence_{version}.joblib"
        joblib.dump(pipe, path)
        await db().ml_models.update_many({}, {"$set": {"activo": False}})
        await db().ml_models.insert_one(
            {
                "version": version,
                "ruta": str(path),
                "activo": True,
                "creadoEn": datetime.now(UTC),
                "creadoPor": user_email,
                "ejemplosSemilla": n_seed,
                "ejemplosDecisiones": len(texts) - n_seed,
                "metricas": metrics,
            }
        )
        self._pipe, self._version = pipe, version
        return {"version": version, "metricas": metrics}

    async def activate(self, version: str) -> None:
        doc = await db().ml_models.find_one({"version": version})
        if not doc or not Path(doc["ruta"]).exists():
            raise KeyError("Versión no encontrada")
        await db().ml_models.update_many({}, {"$set": {"activo": False}})
        await db().ml_models.update_one({"version": version}, {"$set": {"activo": True}})
        self._pipe, self._version = None, None

    def _top_terms(self, text: str, k: int = 5) -> list[dict]:
        feats: FeatureUnion = self._pipe.named_steps["feats"]
        word_vec: TfidfVectorizer = dict(feats.transformer_list)["word"]
        coef = self._pipe.named_steps["clf"].coef_[0][: len(word_vec.vocabulary_)]
        x = word_vec.transform([text])
        names = word_vec.get_feature_names_out()
        contrib = [(names[j], float(x[0, j] * coef[j])) for j in x.nonzero()[1]]
        contrib.sort(key=lambda t: abs(t[1]), reverse=True)
        return [{"termino": n, "peso": round(w, 3), "haciaValido": w > 0} for n, w in contrib[:k]]

    async def predict(self, text: str, umbral_confianza: float = 0.65) -> dict:
        await self._ensure()
        clean = anonymize(text)
        prob = float(self._pipe.predict_proba([clean])[0][1])
        valido = prob >= 0.5
        confianza = prob if valido else 1 - prob
        fuente = "modelo"
        regla, claves = rule_score(clean)
        if confianza < umbral_confianza and regla is not None:
            valido, fuente = bool(regla), "reglas"
        return {
            "valido": valido,
            "probabilidadValido": round(prob, 3),
            "confianza": round(confianza, 3),
            "fuente": fuente,
            "terminos": self._top_terms(clean),
            "palabrasClave": claves,
            "modelVersion": self._version,
            "recomendacion": "Cuenta para fase" if valido else "No debería contar para fase (motivo no académico)",
        }


classifier = EvidenceClassifier()
