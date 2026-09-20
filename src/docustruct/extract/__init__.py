"""Extracción estructurada con VLM: cliente OpenAI-compatible, parseo y confianza."""

from docustruct.extract.parsing import ErrorParseo, extraer_bloque_json, parsear_factura
from docustruct.extract.vlm import ClienteVLM, ErrorExtraccion, ResultadoVLM

__all__ = [
    "ClienteVLM",
    "ErrorExtraccion",
    "ErrorParseo",
    "ResultadoVLM",
    "extraer_bloque_json",
    "parsear_factura",
]
