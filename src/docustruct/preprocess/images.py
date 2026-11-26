"""Carga de imágenes sueltas y utilidades de codificación para el VLM."""

import base64
import io
from typing import TYPE_CHECKING

from docustruct.config import get_settings
from docustruct.preprocess.pdf import pdf_a_imagenes

if TYPE_CHECKING:  # pragma: no cover - solo para tipado
    from PIL import Image

#: Píxeles máximos de una imagen subida antes de decodificarla (~50 MP: un
#: escaneo A4 a 600 dpi ronda 35 MP). Evita "bombas de descompresión": PIL solo
#: avisa hasta ~179 MP y un PNG pequeño puede declarar dimensiones enormes.
MAX_PIXELES_IMAGEN = 50_000_000


def cargar_imagen(datos: bytes, max_lado: int | None = None) -> "Image.Image":
    """Carga una imagen desde bytes, la endereza, la convierte a RGB y acota su lado mayor.

    La foto de una factura hecha con el móvil guarda los píxeles como los da el
    sensor y el giro en la etiqueta EXIF ``Orientation``: un visor la muestra
    derecha, pero ``convert`` no aplica el giro y el PNG que se envía al VLM (y que
    ve el revisor en la UI) no lleva EXIF, así que llegaba tumbada o boca abajo.
    """
    from PIL import Image, ImageOps  # import perezoso

    max_lado = max_lado or get_settings().max_lado_imagen
    imagen = Image.open(io.BytesIO(datos))
    ancho, alto = imagen.size  # Image.open solo lee la cabecera: aún no decodifica
    if ancho * alto > MAX_PIXELES_IMAGEN:
        raise ValueError(
            f"Imagen demasiado grande ({ancho}x{alto} px; máximo {MAX_PIXELES_IMAGEN} píxeles)"
        )
    ImageOps.exif_transpose(imagen, in_place=True)
    imagen = imagen.convert("RGB")
    imagen.thumbnail((max_lado, max_lado), Image.Resampling.LANCZOS)
    return imagen


def imagen_a_base64_png(imagen: "Image.Image") -> str:
    """Codifica una imagen PIL como PNG en base64 (para la API OpenAI-compatible)."""
    contenedor = io.BytesIO()
    imagen.save(contenedor, format="PNG")
    return base64.b64encode(contenedor.getvalue()).decode("ascii")


def documento_a_imagenes(datos: bytes, nombre: str = "") -> list["Image.Image"]:
    """Convierte un documento (PDF o imagen) en la lista de imágenes a extraer.

    El formato se decide por el contenido, igual que en la API al subirlo: la
    extensión del nombre que puso el cliente no es fiable (``scan.jfif`` es un
    JPEG válido y ``factura.pdf`` puede ser una foto). ``nombre`` solo se usa
    en el mensaje de error.
    """
    if datos[:5] == b"%PDF-":
        return pdf_a_imagenes(datos)
    from PIL import UnidentifiedImageError  # import perezoso

    try:
        return [cargar_imagen(datos)]
    except UnidentifiedImageError as excepcion:
        raise ValueError(f"Formato de documento no soportado: {nombre or '?'}") from excepcion
