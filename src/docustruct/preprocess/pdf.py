"""Conversión de PDF a imágenes PIL con pypdfium2 (import perezoso).

Se limita el lado mayor de cada página (por defecto 1280 px,
``DS_MAX_LADO_IMAGEN``) para controlar la VRAM del encoder de visión del VLM,
y el número de páginas procesadas (``DS_MAX_PAGINAS_PDF``).
"""

from typing import TYPE_CHECKING

from docustruct.config import get_settings

if TYPE_CHECKING:  # pragma: no cover - solo para tipado
    from PIL import Image


def pdf_a_imagenes(
    datos: bytes,
    max_lado: int | None = None,
    max_paginas: int | None = None,
) -> list["Image.Image"]:
    """Renderiza las páginas de un PDF como imágenes RGB con lado mayor acotado."""
    import pypdfium2 as pdfium  # import perezoso: binario nativo
    from PIL import Image

    ajustes = get_settings()
    max_lado = max_lado or ajustes.max_lado_imagen
    max_paginas = max_paginas or ajustes.max_paginas_pdf

    documento = pdfium.PdfDocument(datos)
    try:
        imagenes: list[Image.Image] = []
        for indice in range(min(len(documento), max_paginas)):
            pagina = documento[indice]
            # scale=2.0 sobre 72 dpi ≈ 144 dpi: nítido para texto de factura.
            imagen = pagina.render(scale=2.0).to_pil().convert("RGB")
            imagen.thumbnail((max_lado, max_lado), Image.Resampling.LANCZOS)
            imagenes.append(imagen)
        return imagenes
    finally:
        documento.close()
