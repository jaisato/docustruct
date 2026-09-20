"""Orquestador de reglas de negocio sobre una factura extraída.

Combina la validación de identificadores fiscales (``nif``), la coherencia de
fechas y campos obligatorios, y el cuadre contable (``totals``), y produce un
:class:`~docustruct.validate.report.ValidationReport` con un **score
determinista** en [0, 1]:

    ``score = max(0, 1 - 0.15 * n_errores - 0.03 * n_warnings)``

El score es reproducible (sin modelos de por medio) y alimenta, junto con el
acuerdo entre pasadas del VLM, la decisión de auto-aprobación
(``docustruct.extract.confidence``).
"""

from decimal import Decimal
from typing import TYPE_CHECKING

from docustruct.config import get_settings
from docustruct.validate import nif as nif_mod
from docustruct.validate import totals
from docustruct.validate.report import Problema, ValidationReport

if TYPE_CHECKING:  # pragma: no cover - solo para tipado
    from docustruct.schemas.factura import FacturaExtraida

PESO_ERROR = 0.15
PESO_WARNING = 0.03


def evaluar(
    factura: "FacturaExtraida", tolerancia_centimos: int | None = None
) -> ValidationReport:
    """Evalúa todas las reglas de negocio y devuelve el informe con score."""
    if tolerancia_centimos is None:
        tolerancia_centimos = get_settings().tolerancia_centimos

    errores: list[Problema] = []
    warnings: list[Problema] = []

    # --- Identificación de las partes -----------------------------------
    if not factura.emisor.nombre.strip():
        errores.append(
            Problema(codigo="E_EMISOR_SIN_NOMBRE", campo="emisor.nombre",
                     mensaje="El emisor no tiene nombre o razón social")
        )
    if not factura.emisor.nif:
        errores.append(
            Problema(codigo="E_EMISOR_SIN_NIF", campo="emisor.nif",
                     mensaje="El emisor no tiene NIF (obligatorio en factura)")
        )
    elif not nif_mod.validar_nif(factura.emisor.nif):
        errores.append(
            Problema(codigo="E_NIF_EMISOR_INVALIDO", campo="emisor.nif",
                     mensaje=f"NIF del emisor con control incorrecto: {factura.emisor.nif}")
        )

    if not factura.receptor.nif:
        warnings.append(
            Problema(codigo="W_RECEPTOR_SIN_NIF", campo="receptor.nif",
                     mensaje="El receptor no tiene NIF (revisar si es simplificada)")
        )
    elif not nif_mod.validar_nif(factura.receptor.nif):
        errores.append(
            Problema(codigo="E_NIF_RECEPTOR_INVALIDO", campo="receptor.nif",
                     mensaje=f"NIF del receptor con control incorrecto: {factura.receptor.nif}")
        )

    # --- Identificación del documento -----------------------------------
    if not factura.numero_factura.strip():
        errores.append(
            Problema(codigo="E_SIN_NUMERO", campo="numero_factura",
                     mensaje="Falta el número de factura")
        )
    if factura.fecha_emision is None:
        warnings.append(
            Problema(codigo="W_SIN_FECHA_EMISION", campo="fecha_emision",
                     mensaje="No se ha extraído la fecha de emisión")
        )
    if (
        factura.fecha_emision is not None
        and factura.fecha_vencimiento is not None
        and factura.fecha_vencimiento < factura.fecha_emision
    ):
        warnings.append(
            Problema(codigo="W_VENCIMIENTO_ANTERIOR", campo="fecha_vencimiento",
                     mensaje="La fecha de vencimiento es anterior a la de emisión")
        )
    if factura.total <= Decimal("0"):
        warnings.append(
            Problema(codigo="W_TOTAL_NO_POSITIVO", campo="total",
                     mensaje="Total cero o negativo (¿rectificativa o abono?)")
        )

    # --- Cuadre contable --------------------------------------------------
    errores_cuadre, warnings_cuadre = totals.comprobar_cuadre(
        factura, tolerancia_centimos=tolerancia_centimos
    )
    errores.extend(errores_cuadre)
    warnings.extend(warnings_cuadre)

    score = max(0.0, 1.0 - PESO_ERROR * len(errores) - PESO_WARNING * len(warnings))
    return ValidationReport(
        errores=errores,
        warnings=warnings,
        score=round(score, 3),
        ok=not errores,
    )
