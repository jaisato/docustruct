"""Entrada de documentos: almacenamiento de originales, cola RQ y job de proceso."""

from docustruct.intake.queue import encolar_procesamiento
from docustruct.intake.storage import guardar_original, leer_original

__all__ = ["encolar_procesamiento", "guardar_original", "leer_original"]
