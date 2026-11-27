"""Tests del preprocesado: PDF -> imágenes acotadas y carga de imágenes."""

import io

import pytest

from docustruct.preprocess import documento_a_imagenes, imagen_a_base64_png
from docustruct.synth.render import factura_a_pdf


def test_pdf_a_imagenes_respeta_lado_maximo(tmp_path, factura_valida):
    ruta = factura_a_pdf(factura_valida, tmp_path / "f.pdf")
    imagenes = documento_a_imagenes(ruta.read_bytes(), "f.pdf")
    assert len(imagenes) >= 1
    for imagen in imagenes:
        assert max(imagen.size) <= 1280
        assert imagen.mode == "RGB"


def test_imagen_suelta_y_base64(tmp_path):
    from PIL import Image

    contenedor = io.BytesIO()
    Image.new("RGB", (2000, 900), "white").save(contenedor, format="PNG")
    imagenes = documento_a_imagenes(contenedor.getvalue(), "escaneo.png")
    assert len(imagenes) == 1
    assert max(imagenes[0].size) <= 1280
    b64 = imagen_a_base64_png(imagenes[0])
    assert isinstance(b64, str) and len(b64) > 100


def test_formato_se_decide_por_contenido_no_por_extension():
    from PIL import Image

    contenedor = io.BytesIO()
    Image.new("RGB", (300, 200), "white").save(contenedor, format="JPEG")
    # Extensión engañosa o desconocida: el contenido manda.
    assert len(documento_a_imagenes(contenedor.getvalue(), "foto.pdf")) == 1
    assert len(documento_a_imagenes(contenedor.getvalue(), "scan.jfif")) == 1


def _foto(formato: str, orientacion: int | None) -> bytes:
    """Una «foto» de 400 x 200 con un punto negro arriba a la izquierda y, si se da,
    la orientación EXIF con la que la guarda la cámara de un móvil."""
    from PIL import Image

    imagen = Image.new("RGB", (400, 200), "white")
    imagen.paste((0, 0, 0), (0, 0, 20, 20))
    exif = Image.Exif()
    if orientacion:
        exif[0x0112] = orientacion
    contenedor = io.BytesIO()
    imagen.save(contenedor, format=formato, exif=exif)
    return contenedor.getvalue()


@pytest.mark.parametrize("formato", ["JPEG", "PNG", "WEBP", "TIFF"])
@pytest.mark.parametrize(
    ("orientacion", "tamano", "esquina"),
    # 6: tomada en vertical, se ve derecha girándola 90° a la derecha; 8, a la
    # izquierda; 3, boca abajo. 1 o sin etiqueta: tal cual.
    [
        (6, (200, 400), (195, 4)),
        (8, (200, 400), (4, 395)),
        (3, (400, 200), (395, 195)),
        (1, (400, 200), (4, 4)),
        (None, (400, 200), (4, 4)),
    ],
)
def test_la_foto_de_una_factura_llega_derecha(formato, orientacion, tamano, esquina):
    """El PNG para el VLM no lleva EXIF: la foto de un móvil le llegaba tumbada."""
    (imagen,) = documento_a_imagenes(_foto(formato, orientacion), "foto")
    assert imagen.size == tamano
    # El punto negro, donde se ve en un visor (JPEG y WebP mueven algo los valores)
    assert max(imagen.getpixel(esquina)) < 100


def test_contenido_no_soportado_da_error_claro():
    import pytest

    with pytest.raises(ValueError, match="no soportado"):
        documento_a_imagenes(b"esto no es una imagen", "nota.png")


def test_imagen_con_dimensiones_gigantes_se_rechaza_sin_decodificar(monkeypatch):
    import pytest
    from PIL import Image

    from docustruct.preprocess import images

    monkeypatch.setattr(images, "MAX_PIXELES_IMAGEN", 1000)
    contenedor = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(contenedor, format="PNG")
    with pytest.raises(ValueError, match="demasiado grande"):
        documento_a_imagenes(contenedor.getvalue(), "x.png")


def test_escala_render_acotada_para_paginas_gigantes():
    from docustruct.preprocess.pdf import escala_render

    assert escala_render(595, 842, 1280) == 2.0  # A4: escala nominal
    escala = escala_render(14400, 14400, 1280)  # MediaBox máximo de PDF
    assert 14400 * escala <= 2 * 1280
