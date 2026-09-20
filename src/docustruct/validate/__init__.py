"""Validación determinista: identificadores fiscales, cuadres contables y reglas."""

from docustruct.validate.report import Problema, ValidationReport
from docustruct.validate.rules import evaluar

__all__ = ["Problema", "ValidationReport", "evaluar"]
