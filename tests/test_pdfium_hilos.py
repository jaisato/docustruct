"""PDFium no admite llamadas simultáneas desde varios hilos: ``pdf_a_imagenes`` las serializa.

Con la cola inline, la API procesa cada subida en un hilo del pool, así que dos
PDF subidos a la vez llegarían a PDFium a la vez. Un doble de ``PdfDocument``
cuenta cuántos documentos hay abiertos en cada llamada a PDFium (apertura,
render, cierre): el primero, recién abierto, espera un poco a ver si entra el
segundo; con el candado nunca entra (y el primero sigue tras la espera), sin él
entraría en ese hueco. La ruta de imágenes sueltas no pasa por PDFium y no toma
el candado. Sin sleeps más allá de esa espera acotada.
"""

import io
import threading

import pypdfium2 as pdfium
from PIL import Image

from docustruct.preprocess import documento_a_imagenes, pdf

#: Lo que el primer documento espera a que entre el segundo (solo pasa sin candado).
ESPERA = 0.3
ESPERA_MAXIMA = 5.0


class ContadorDeDocumentos:
    """Doble de ``pypdfium2.PdfDocument`` de una página que mide la simultaneidad."""

    def __init__(self) -> None:
        self.candado = threading.Lock()
        self.abiertos = 0
        self.maximo_simultaneos = 0
        self.segundo_ha_entrado = threading.Event()
        #: Si el segundo documento llegó a abrirse mientras el primero seguía abierto.
        self.solapados = False
        self.aperturas = 0
        self.renders = 0

    def __call__(self, datos: bytes) -> "_Documento":
        return _Documento(self)

    def anotar(self) -> None:
        """Una llamada a PDFium con ``abiertos`` documentos: registra el máximo visto."""
        with self.candado:
            self.maximo_simultaneos = max(self.maximo_simultaneos, self.abiertos)


class _Bitmap:
    def __init__(self, imagen: Image.Image) -> None:
        self.imagen = imagen

    def to_pil(self) -> Image.Image:
        return self.imagen


class _Pagina:
    def __init__(self, contador: ContadorDeDocumentos) -> None:
        self.contador = contador

    def get_size(self) -> tuple[float, float]:
        self.contador.anotar()
        return 595.0, 842.0

    def render(self, scale: float) -> _Bitmap:
        with self.contador.candado:
            self.contador.renders += 1
        self.contador.anotar()
        return _Bitmap(Image.new("RGB", (6, 8), "white"))


class _Documento:
    def __init__(self, contador: ContadorDeDocumentos) -> None:
        self.contador = contador
        with contador.candado:
            contador.aperturas += 1
            contador.abiertos += 1
            soy_el_primero = contador.aperturas == 1
        contador.anotar()
        if soy_el_primero:
            # Con candado nadie entra mientras este sigue abierto: agota la espera.
            contador.solapados = contador.segundo_ha_entrado.wait(ESPERA)
        else:
            contador.segundo_ha_entrado.set()

    def __len__(self) -> int:
        return 1

    def __getitem__(self, indice: int) -> _Pagina:
        return _Pagina(self.contador)

    def close(self) -> None:
        self.contador.anotar()
        with self.contador.candado:
            self.contador.abiertos -= 1


def test_dos_pdf_a_la_vez_no_tocan_pdfium_a_la_vez(monkeypatch):
    contador = ContadorDeDocumentos()
    monkeypatch.setattr(pdfium, "PdfDocument", contador)
    resultados: list[list[Image.Image]] = []
    hilos = [
        threading.Thread(target=lambda: resultados.append(pdf.pdf_a_imagenes(b"%PDF-1.7")))
        for _ in range(2)
    ]
    for hilo in hilos:
        hilo.start()
    for hilo in hilos:
        hilo.join(ESPERA_MAXIMA)
    assert not any(hilo.is_alive() for hilo in hilos)
    assert [len(imagenes) for imagenes in resultados] == [1, 1]  # las dos han terminado
    assert all(imagenes[0].size == (6, 8) for imagenes in resultados)
    assert (contador.aperturas, contador.renders) == (2, 2)
    assert contador.maximo_simultaneos == 1  # el segundo esperó a que el primero cerrara
    assert contador.abiertos == 0  # y los dos documentos se han cerrado
    assert not contador.solapados  # el primero agotó su espera a solas


def test_una_imagen_suelta_no_toma_el_candado_de_pdfium():
    """La ruta de imágenes no pasa por PDFium: se procesa aunque el candado esté cogido."""
    contenedor = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(contenedor, format="PNG")
    resultados: list[list[Image.Image]] = []
    hilo = threading.Thread(
        target=lambda: resultados.append(documento_a_imagenes(contenedor.getvalue(), "foto.png"))
    )
    with pdf._CANDADO_PDFIUM:  # como si otro hilo estuviera renderizando un PDF
        hilo.start()
        hilo.join(ESPERA_MAXIMA)
        assert not hilo.is_alive(), "la imagen ha esperado al candado de PDFium"
    assert len(resultados) == 1
    assert [imagen.size for imagen in resultados[0]] == [(8, 8)]
