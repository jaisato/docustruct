"""Conversión de PDF a imágenes PIL con pypdfium2 (import perezoso).

Se limita el lado mayor de cada página (por defecto 1280 px,
``DS_MAX_LADO_IMAGEN``) para controlar la VRAM del encoder de visión del VLM,
y el número de páginas procesadas (``DS_MAX_PAGINAS_PDF``). La escala de
render se acota por el tamaño declarado de cada página: un PDF con un
``MediaBox`` gigante no puede forzar un bitmap de gigas en memoria.

PDFium no admite llamadas simultáneas desde varios hilos, ni siquiera sobre
documentos distintos (pueden corromper o tumbar el proceso), así que toda la
operación, del ``PdfDocument`` al ``close``, va bajo un candado único del
proceso: con la cola inline la API procesa cada subida en un hilo del pool, y la
UI de revisión renderiza desde los hilos de Gradio. El worker RQ, con un
trabajo por proceso, no lo nota.
"""

import threading
from typing import TYPE_CHECKING

from docustruct.config import get_settings

if TYPE_CHECKING:  # pragma: no cover - solo para tipado
    from PIL import Image

#: Escala nominal de render (72 dpi x 2 ≈ 144 dpi: nítido para texto de factura).
_ESCALA_RENDER = 2.0
#: El bitmap renderizado nunca supera ``_SOBREMUESTREO`` veces el lado máximo
#: final (margen para que el ``thumbnail`` posterior suavice el texto).
_SOBREMUESTREO = 2
#: Serializa las llamadas a PDFium de todo el proceso (ver la docstring del módulo).
_CANDADO_PDFIUM = threading.Lock()


def escala_render(ancho_pt: float, alto_pt: float, max_lado: int) -> float:
    """Escala de render de una página acotada para no superar ``2 * max_lado`` px."""
    lado_pt = max(ancho_pt, alto_pt, 1.0)
    return min(_ESCALA_RENDER, _SOBREMUESTREO * max_lado / lado_pt)


def pdf_a_imagenes(
    datos: bytes,
    max_lado: int | None = None,
    max_paginas: int | None = None,
) -> list["Image.Image"]:
    """Renderiza las páginas de un PDF como imágenes RGB con lado mayor acotado.

    De un hilo en un hilo: mientras un documento se abre, renderiza o cierra,
    ningún otro hilo del proceso toca PDFium. Bajo el candado queda toda la vida
    del documento, ``convert("RGB")`` incluido (copia el bitmap: lo que sale ya
    no comparte memoria con PDFium); el ``thumbnail``, solo PIL, va fuera.
    """
    import pypdfium2 as pdfium  # import perezoso: binario nativo
    from PIL import Image

    ajustes = get_settings()
    max_lado = max_lado or ajustes.max_lado_imagen
    max_paginas = max_paginas or ajustes.max_paginas_pdf

    imagenes: list[Image.Image] = []
    with _CANDADO_PDFIUM:
        documento = pdfium.PdfDocument(datos)
        try:
            for indice in range(min(len(documento), max_paginas)):
                pagina = documento[indice]
                ancho, alto = pagina.get_size()
                escala = escala_render(ancho, alto, max_lado)
                imagenes.append(pagina.render(scale=escala).to_pil().convert("RGB"))
        finally:
            documento.close()
    for imagen in imagenes:
        imagen.thumbnail((max_lado, max_lado), Image.Resampling.LANCZOS)
    return imagenes
