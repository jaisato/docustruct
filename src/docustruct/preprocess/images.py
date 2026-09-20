"""Carga de imágenes sueltas y utilidades de codificación para el VLM."""

import base64
import io
from typing import TYPE_CHECKING

from docustruct.config import get_settings
from docustruct.preprocess.pdf import pdf_a_imagenes

if TYPE_CHECKING:  # pragma: no cover - solo para tipado
    from PIL import Image

_EXTENSIONES_IMAGEN = (".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp")


def cargar_imagen(datos: bytes, max_lado: int | None = None) -> "Image.Image":
    """Carga una imagen desde bytes, la convierte a RGB y acota su lado mayor."""
    from PIL import Image  # import perezoso

    max_lado = max_lado or get_settings().max_lado_imagen
    imagen = Image.open(io.BytesIO(datos)).convert("RGB")
    imagen.thumbnail((max_lado, max_lado), Image.Resampling.LANCZOS)
    return imagen


def imagen_a_base64_png(imagen: "Image.Image") -> str:
    """Codifica una imagen PIL como PNG en base64 (para la API OpenAI-compatible)."""
    contenedor = io.BytesIO()
    imagen.save(contenedor, format="PNG")
    return base64.b64encode(contenedor.getvalue()).decode("ascii")


def documento_a_imagenes(datos: bytes, nombre: str = "") -> list["Image.Image"]:
    """Convierte un documento (PDF o imagen) en la lista de imágenes a extraer."""
    if datos[:5] == b"%PDF-" or nombre.lower().endswith(".pdf"):
        return pdf_a_imagenes(datos)
    if nombre and not nombre.lower().endswith(_EXTENSIONES_IMAGEN):
        raise ValueError(f"Formato de documento no soportado: {nombre}")
    return [cargar_imagen(datos)]
