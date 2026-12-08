from enum import StrEnum


class Role(StrEnum):
    ADMIN = "ADMIN"
    RECTORADO = "RECTORADO"
    VICERRECTORADO = "VICERRECTORADO"
    DECE = "DECE"
    DPEI = "DPEI"


ALL_ROLES = tuple(Role)
# Pueden subir notas, confirmar fases y decidir evidencias. RECTORADO es solo lectura.
OPERATORS = (Role.ADMIN, Role.DPEI, Role.VICERRECTORADO, Role.DECE)
