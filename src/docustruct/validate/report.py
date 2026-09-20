"""Modelos del informe de validación compartidos por ``totals`` y ``rules``."""

from typing import Literal

from pydantic import BaseModel, Field

Severidad = Literal["error", "warning"]


class Problema(BaseModel):
    """Un problema detectado por la validación determinista."""

    codigo: str = Field(description="Código estable del problema (p. ej. E_NIF_EMISOR)")
    campo: str = Field(description="Ruta del campo afectado (p. ej. lineas[2].importe)")
    mensaje: str = Field(description="Descripción legible en español")


class ValidationReport(BaseModel):
    """Resultado de la validación: errores, avisos y score determinista 0-1."""

    errores: list[Problema] = Field(default_factory=list)
    warnings: list[Problema] = Field(default_factory=list)
    score: float = Field(default=1.0, ge=0.0, le=1.0)
    ok: bool = True

    def severidad_de(self, campo: str) -> Severidad | None:
        """Severidad asociada a un campo (o a sus subcampos). ``None`` si está limpio.

        ``severidad_de("lineas")`` cubre también ``lineas[0].importe``, etc.
        """
        for problema in self.errores:
            if _afecta(problema.campo, campo):
                return "error"
        for problema in self.warnings:
            if _afecta(problema.campo, campo):
                return "warning"
        return None


def _afecta(campo_problema: str, campo_consultado: str) -> bool:
    return (
        campo_problema == campo_consultado
        or campo_problema.startswith(campo_consultado + ".")
        or campo_problema.startswith(campo_consultado + "[")
    )
