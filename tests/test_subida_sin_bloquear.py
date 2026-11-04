"""Una subida parada en el almacén (o en la cola) no bloquea el resto de peticiones.

``subir_factura`` es ``async`` (lee el fichero con ``await``), pero el almacén
(boto3 o ficheros) y el encolado (redis-py, o el trabajo entero con la cola
inline) son síncronos: ejecutados en el bucle de eventos, una subida que
esperase los tiempos acotados del almacén (hasta ``DS_S3_*`` segundos) detenía
todas las demás peticiones, ``/health`` incluida. Ahora van al pool de hilos.

El test bloquea la llamada con un ``threading.Event`` y, con la subida parada
dentro, pide ``/health`` desde el hilo principal por el mismo ``TestClient`` (el
mismo bucle de eventos): tiene que responder antes de que la subida se libere.
Sin sleeps, solo esperas con tiempo límite: contra el código anterior ``/health``
no llega hasta que el bloqueo vence (``ESPERA_MAXIMA``) y la aserción falla.
"""

import threading

import pytest
from fastapi.testclient import TestClient

from docustruct.api.app import create_app
from docustruct.db import models
from docustruct.intake import queue as cola
from docustruct.intake import storage
from tests.test_original_almacen import NOMBRE, PDF

#: Cota de cada espera, en segundos; en el caso bueno no se agota ninguna.
ESPERA_MAXIMA = 5.0


class LlamadaBloqueada:
    """Doble de una llamada síncrona que se queda esperando hasta que el test la libera."""

    def __init__(self, resultado: str) -> None:
        self.resultado = resultado
        self.entrada = threading.Event()  # la llamada ha empezado y está bloqueada
        self.liberar = threading.Event()  # el test la deja terminar
        self.salida = threading.Event()  # la llamada ha dejado de esperar

    def __call__(self, *args, **kwargs) -> str:
        self.entrada.set()
        liberada = self.liberar.wait(ESPERA_MAXIMA)
        self.salida.set()
        assert liberada, "la llamada bloqueada no se ha liberado a tiempo"
        return self.resultado


@pytest.fixture
def cliente(token_api):
    """Dentro del contexto, todas las peticiones comparten el portal (y el bucle de eventos)."""
    with TestClient(create_app(), headers={"Authorization": f"Bearer {token_api}"}) as cliente:
        yield cliente


@pytest.mark.parametrize(
    ("modulo", "funcion", "resultado"),
    [(storage, "guardar_original", f"abc/{NOMBRE}"), (cola, "encolar_procesamiento", "sin-cola")],
    ids=["almacen", "cola"],
)
def test_una_subida_parada_no_detiene_las_demas_peticiones(
    cliente, monkeypatch, modulo, funcion, resultado
):
    bloqueada = LlamadaBloqueada(resultado)
    monkeypatch.setattr(modulo, funcion, bloqueada)
    if funcion == "guardar_original":  # que la subida no procese además la factura inline
        monkeypatch.setattr(cola, "encolar_procesamiento", lambda invoice_id: "sin-cola")
    respuestas: dict[str, object] = {}

    def subir() -> None:
        respuestas["subida"] = cliente.post(
            "/invoices", files={"file": (NOMBRE, PDF, "application/pdf")}
        )

    hilo = threading.Thread(target=subir, daemon=True)
    hilo.start()
    assert bloqueada.entrada.wait(ESPERA_MAXIMA), "la subida no ha llegado a la llamada"

    # La subida sigue parada dentro de la llamada: otra petición tiene que servirse.
    salud = cliente.get("/health")
    assert salud.status_code == 200
    assert hilo.is_alive()
    assert not bloqueada.salida.is_set(), "/health ha tenido que esperar a que la subida acabase"

    bloqueada.liberar.set()
    hilo.join(ESPERA_MAXIMA)
    assert not hilo.is_alive()
    respuesta = respuestas["subida"]
    assert respuesta.status_code == 201, respuesta.text
    assert (respuesta.json()["job"], respuesta.json()["estado"]) == ("sin-cola", models.RECEIVED)
