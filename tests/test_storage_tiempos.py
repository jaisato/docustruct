"""Tiempos de espera y reintentos del cliente S3: la ``Config`` llega a boto3 y acota el 503.

Con los valores por defecto de boto3 (60 s por conexión y por lectura, hasta
cinco intentos) un almacén que no respondía tardaba minutos en dar el 503. Los
dos servidores de aquí escuchan en loopback y no salen a la red: uno acepta la
conexión y no responde nunca (tiempo de espera de lectura) y el otro es un
puerto cerrado (conexión rechazada).
"""

import socket
import threading
import time

import boto3
import pytest
from botocore.config import Config
from botocore.exceptions import EndpointConnectionError, ReadTimeoutError
from fastapi.testclient import TestClient

from docustruct.api.app import create_app
from docustruct.config import get_settings
from docustruct.db import base as db_base
from docustruct.db import models
from docustruct.intake import storage


@pytest.fixture
def backend_s3(monkeypatch):
    """Backend S3 con credenciales de prueba; cada test fija el endpoint que necesita."""
    monkeypatch.setenv("DS_STORAGE_BACKEND", "s3")
    monkeypatch.setenv("DS_S3_ACCESS_KEY", "pruebas")
    monkeypatch.setenv("DS_S3_SECRET_KEY", "pruebas-secreta")
    get_settings.cache_clear()


@pytest.fixture
def llamadas_a_boto3(monkeypatch) -> list[dict]:
    """Sustituye ``boto3.client`` por un doble que guarda los argumentos de cada llamada."""
    llamadas: list[dict] = []

    def cliente_falso(servicio, **kwargs):
        llamadas.append({"servicio": servicio, **kwargs})
        return object()

    monkeypatch.setattr(boto3, "client", cliente_falso)
    return llamadas


def test_config_por_defecto_llega_a_boto3(backend_s3, llamadas_a_boto3):
    storage._cliente_s3(get_settings())
    (llamada,) = llamadas_a_boto3
    assert llamada["servicio"] == "s3"
    assert llamada["endpoint_url"] == "http://localhost:9002"
    assert llamada["aws_access_key_id"] == "pruebas"
    assert llamada["aws_secret_access_key"] == "pruebas-secreta"
    configuracion = llamada["config"]
    assert isinstance(configuracion, Config)
    assert configuracion.connect_timeout == 3
    assert configuracion.read_timeout == 10
    # total_max_attempts cuenta el primer intento (max_attempts serían los reintentos).
    assert configuracion.retries == {"mode": "standard", "total_max_attempts": 3}


def test_config_del_entorno_llega_a_boto3(backend_s3, llamadas_a_boto3, monkeypatch):
    monkeypatch.setenv("DS_S3_CONNECT_TIMEOUT_SECONDS", "1.5")
    monkeypatch.setenv("DS_S3_READ_TIMEOUT_SECONDS", "4")
    monkeypatch.setenv("DS_S3_MAX_ATTEMPTS", "1")
    get_settings.cache_clear()
    storage._cliente_s3(get_settings())
    configuracion = llamadas_a_boto3[0]["config"]
    assert (configuracion.connect_timeout, configuracion.read_timeout) == (1.5, 4)
    assert configuracion.retries == {"mode": "standard", "total_max_attempts": 1}


class ServidorMudo:
    """Acepta cada conexión y no responde nunca: cada intento acaba en ``ReadTimeoutError``."""

    def __init__(self) -> None:
        self.escucha = socket.socket()
        self.escucha.bind(("127.0.0.1", 0))
        self.escucha.listen()
        self.puerto: int = self.escucha.getsockname()[1]
        self.conexiones: list[socket.socket] = []
        threading.Thread(target=self._aceptar, daemon=True).start()

    def _aceptar(self) -> None:
        while True:
            try:
                conexion, _ = self.escucha.accept()
            except OSError:  # escucha cerrada
                return
            self.conexiones.append(conexion)

    def conexiones_recibidas(self, al_menos: int) -> int:
        """El hilo que acepta puede ir un instante por detrás del cliente."""
        limite = time.monotonic() + 2
        while len(self.conexiones) < al_menos and time.monotonic() < limite:
            time.sleep(0.01)
        return len(self.conexiones)

    def cerrar(self) -> None:
        self.escucha.close()
        for conexion in self.conexiones:
            conexion.close()


@pytest.fixture
def servidor_mudo(backend_s3, monkeypatch):
    """Endpoint S3 que no responde, 0,2 s de espera de lectura y dos intentos en total."""
    servidor = ServidorMudo()
    monkeypatch.setenv("DS_S3_ENDPOINT", f"http://127.0.0.1:{servidor.puerto}")
    monkeypatch.setenv("DS_S3_READ_TIMEOUT_SECONDS", "0.2")
    monkeypatch.setenv("DS_S3_MAX_ATTEMPTS", "2")
    get_settings.cache_clear()
    yield servidor
    servidor.cerrar()


@pytest.fixture
def puerto_cerrado(backend_s3, monkeypatch) -> int:
    """Puerto de loopback en el que no escucha nadie: la conexión se rechaza al instante."""
    with socket.socket() as sonda:
        sonda.bind(("127.0.0.1", 0))
        puerto = sonda.getsockname()[1]
    monkeypatch.setenv("DS_S3_ENDPOINT", f"http://127.0.0.1:{puerto}")
    monkeypatch.setenv("DS_S3_MAX_ATTEMPTS", "1")
    get_settings.cache_clear()
    return puerto


def test_almacen_que_no_responde_agota_los_intentos_en_segundos(servidor_mudo):
    inicio = time.monotonic()
    with pytest.raises(storage.AlmacenNoDisponible, match="ReadTimeoutError") as error:
        storage.leer_original("abc/f.pdf")
    transcurrido = time.monotonic() - inicio
    assert isinstance(error.value.__cause__, ReadTimeoutError)
    # Dos intentos en total (uno más un reintento), cada uno con su conexión.
    assert servidor_mudo.conexiones_recibidas(al_menos=2) == 2
    # 2 × 0,2 s más una espera aleatoria de menos de 1 s: lejos de los 60 s de boto3.
    assert transcurrido < 10


def test_conexion_rechazada_sin_reintentos_falla_al_instante(puerto_cerrado):
    inicio = time.monotonic()
    with pytest.raises(storage.AlmacenNoDisponible) as error:
        storage.leer_original("abc/f.pdf")
    assert isinstance(error.value.__cause__, EndpointConnectionError)
    assert time.monotonic() - inicio < 5


def test_api_responde_503_en_segundos_con_el_almacen_mudo(servidor_mudo, token_api):
    with TestClient(create_app(), headers={"Authorization": f"Bearer {token_api}"}) as cliente:
        with db_base.crear_sesion() as sesion:
            factura_db = models.Invoice(
                filename="f.pdf", content_type="application/pdf", storage_key="abc/f.pdf"
            )
            sesion.add(factura_db)
            sesion.commit()
            invoice_id = factura_db.id
        inicio = time.monotonic()
        respuesta = cliente.get(f"/invoices/{invoice_id}/file")
        transcurrido = time.monotonic() - inicio
    assert respuesta.status_code == 503
    assert respuesta.json() == {"detail": "Almacén de originales no disponible"}
    assert transcurrido < 10
