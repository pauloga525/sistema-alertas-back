import re
import unicodedata


def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def normalize(s: str | None) -> str:
    """Mayúsculas, sin tildes, espacios colapsados y coma normalizada."""
    if not s:
        return ""
    s = strip_accents(str(s)).upper()
    s = re.sub(r"\s*,\s*", ", ", s)
    return re.sub(r"\s+", " ", s).strip()


def student_key(primer_apellido: str | None, segundo_apellido: str | None, nombres: str | None) -> str:
    ap = " ".join(str(p).strip() for p in [primer_apellido, segundo_apellido] if p and str(p).strip())
    return normalize(f"{ap}, {nombres or ''}")


def subject_key(nombre: str | None) -> str:
    """Clave de asignatura: ignora mayúsculas, tildes, puntos, barras, paréntesis y espacios.

    La plataforma escribe la misma asignatura de varias formas ("Mod. Soldadura" / "Mod Soldadura",
    "MOD.DIBUJO TECNICO APLICADO" / "MOD. DIBUJO TÉCNICO APLICADO", "PRACTICO / EXPERIMENTAL" / "PRÁCTICO EXPERIMENTAL");
    con esta clave todas cuentan como una sola para las fases.
    """
    return re.sub(r"[^A-Z0-9]+", " ", normalize(nombre)).strip()
