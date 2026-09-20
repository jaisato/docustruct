"""Tests del preprocesado: PDF -> imágenes acotadas y carga de imágenes."""

import io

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
