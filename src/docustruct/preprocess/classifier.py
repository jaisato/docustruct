"""Clasificador de tipo de documento — *stub*.

En la versión base todo documento se trata como factura. El punto de extensión
está pensado para enrutar cada tipo (factura, ticket, nómina, formulario...)
hacia su esquema y su prompt específicos.

TODO(jairo): clasificador real. Opciones, de menor a mayor coste:
  1. Heurísticas de texto OCR (palabras clave "FACTURA", "NÓMINA"...).
  2. Pregunta de clasificación al propio VLM (una pasada barata).
  3. Clasificador visual ligero (mobilenet/vit-tiny) afinado con el dataset
     de correcciones.
"""

from typing import Any

TIPOS_SOPORTADOS = ("factura",)


def clasificar_documento(imagen: Any) -> str:
    """Devuelve el tipo de documento. Stub: siempre ``"factura"``."""
    return "factura"
