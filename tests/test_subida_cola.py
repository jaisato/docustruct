"""``POST /invoices`` con la cola de trabajos (Redis) caída: 503 y nada a medias.

El original se guarda y la fila se confirma antes de encolar: si entonces Redis
no está disponible, antes la petición acababa en 500 y la factura se quedaba en
``received`` con su ``storage_key`` y sin trabajo, y nadie la procesaría nunca
(no hay reencolado). Ahora la subida se deshace entera, fila y original, y
responde 503 ``Cola de procesamiento no disponible``. Con ``DS_QUEUE_INLINE=true``
no interviene Redis y nada cambia.

Los backends del almacén son los de ``test_subida_almacen``. Redis es un puerto
de loopback cerrado (el cliente real de redis-py y RQ: conexión rechazada al
instante) o un doble de ``rq.Queue`` para el resto de errores y para la cola en
marcha. Opcionalmente, contra un Redis real (sin worker: el trabajo se queda
encolado)::

    docker run --rm -d --name redis-pruebas -p 127.0.0.1:6379:6379 redis:7-alpine
    DS_TEST_REDIS_URL=redis://127.0.0.1:6379/0 pytest tests/test_subida_cola.py
"""

import logging
import os
import socket
import uuid
from types import SimpleNamespace

import pytest
import rq
from botocore.exceptions import EndpointConnectionError
from fastapi.testclient import TestClient
from redis import exceptions as errores_redis
from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from docustruct.api.app import create_app
from docustruct.config import get_settings
from docustruct.db import models
from docustruct.intake import queue as cola
from docustruct.intake import storage
from tests.test_original_almacen import NOMBRE, URL_CON_CLAVE, ClienteS3Falso
from tests.test_subida_almacen import AlmacenLocal, AlmacenS3, _facturas, _subir

DETALLE_503 = {"detail": "Cola de procesamiento no disponible"}
#: Va en ``DS_REDIS_URL``: no debe salir ni en el log ni en el mensaje de la excepción.
CONTRASENA_REDIS = "contrasena-secreta-de-redis"
REDIS_URL_PRUEBAS = os.environ.get("DS_TEST_REDIS_URL")


def _puerto_cerrado() -> int:
    """Puerto de loopback en el que no escucha nadie: la conexión se rechaza al instante."""
    with socket.socket() as sonda:
        sonda.bind(("127.0.0.1", 0))
        return sonda.getsockname()[1]


@pytest.fixture
def redis_caido(monkeypatch) -> str:
    """Cola RQ (no inline) contra un Redis que no está; devuelve su ``host:puerto``."""
    direccion = f"127.0.0.1:{_puerto_cerrado()}"
    monkeypatch.setenv("DS_QUEUE_INLINE", "false")
    monkeypatch.setenv("DS_REDIS_URL", f"redis://:{CONTRASENA_REDIS}@{direccion}/0")
    get_settings.cache_clear()
    return direccion


class ColaFalsa:
    """``rq.Queue`` en memoria: registra lo que se encola o falla con la excepción indicada."""

    def __init__(self) -> None:
        self.nombre: str | None = None
        self.conexion = None
        self.fallo: Exception | None = None
        self.encolados: list[tuple[str, tuple, dict]] = []

    def __call__(self, name: str, connection=None, **kwargs) -> "ColaFalsa":
        """Lo que hace ``rq.Queue(nombre, connection=...)``."""
        self.nombre, self.conexion = name, connection
        return self

    def enqueue(self, funcion: str, *args, **kwargs) -> SimpleNamespace:
        if self.fallo is not None:
            raise self.fallo
        self.encolados.append((funcion, args, kwargs))
        return SimpleNamespace(id=f"trabajo-{len(self.encolados)}")


@pytest.fixture
def cola_falsa(redis_caido, monkeypatch) -> ColaFalsa:
    """``rq.Queue`` sustituida por el doble (la URL sigue siendo la del puerto cerrado: con el
    doble nadie la usa, y así ningún test habla con un Redis de verdad)."""
    doble = ColaFalsa()
    monkeypatch.setattr(rq, "Queue", doble)
    return doble


@pytest.fixture
def s3(monkeypatch) -> ClienteS3Falso:
    """Backend S3 con el cliente en memoria en lugar del de boto3."""
    cliente = ClienteS3Falso()
    monkeypatch.setenv("DS_STORAGE_BACKEND", "s3")
    monkeypatch.setenv("DS_S3_ACCESS_KEY", "pruebas")
    monkeypatch.setenv("DS_S3_SECRET_KEY", "pruebas-secreta")
    monkeypatch.setattr(storage, "_cliente_s3", lambda ajustes: cliente)
    get_settings.cache_clear()
    return cliente


@pytest.fixture(params=["local", "s3"])
def almacen(request, tmp_path, monkeypatch) -> AlmacenLocal | AlmacenS3:
    if request.param == "s3":
        return AlmacenS3(request.getfixturevalue("s3"))
    return AlmacenLocal(tmp_path / "originales", monkeypatch)


@pytest.fixture
def cliente(token_api):
    """TestClient autenticado que devuelve el 500 en lugar de relanzar la excepción."""
    with TestClient(
        create_app(),
        headers={"Authorization": f"Bearer {token_api}"},
        raise_server_exceptions=False,
    ) as cliente:
        yield cliente


@pytest.fixture
def bd_no_borra_facturas():
    """La base de datos falla al borrar una factura: el commit que deshace la subida no llega."""

    def fallar(sesion, contexto, instancias):
        if any(isinstance(objeto, models.Invoice) for objeto in sesion.deleted):
            raise OperationalError("DELETE", {}, Exception("BD caída"))

    event.listen(Session, "before_flush", fallar)
    yield
    event.remove(Session, "before_flush", fallar)


def _registros_api(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "docustruct.api.app"]


def test_redis_caido_da_503_sin_factura_ni_original(redis_caido, almacen, cliente, caplog):
    """El cliente real de redis-py contra el puerto cerrado: ``ConnectionError`` al encolar."""
    with caplog.at_level(logging.WARNING, logger="docustruct.api.app"):
        respuesta = _subir(cliente)
    assert respuesta.status_code == 503
    assert respuesta.json() == DETALLE_503
    assert _facturas() == []
    assert almacen.vacio()
    registros = _registros_api(caplog)
    assert [r.levelname for r in registros] == ["ERROR"]
    mensaje = registros[0].getMessage()
    assert mensaje.startswith("No se puede encolar el procesamiento de la factura ")
    assert mensaje.endswith(": Cola de procesamiento no disponible (ConnectionError)")
    assert "Ana" not in caplog.text  # ni la clave ni el nombre del fichero
    assert CONTRASENA_REDIS not in caplog.text
    assert redis_caido not in caplog.text  # ni el host y el puerto de Redis


@pytest.mark.parametrize(
    "fallo",
    [
        errores_redis.ConnectionError("Error 111 connecting to redis:6379. Connection refused."),
        errores_redis.BusyLoadingError("Redis is loading the dataset in memory"),
        errores_redis.AuthenticationError("invalid username-password pair"),
        errores_redis.MaxConnectionsError("Too many connections"),
        errores_redis.TimeoutError("Timeout reading from socket"),
    ],
    ids=lambda fallo: type(fallo).__name__,
)
def test_fallos_de_conexion_con_redis_dan_503_sin_factura(cola_falsa, almacen, cliente, fallo):
    """``ConnectionError`` de redis-py y sus subclases, y ``TimeoutError``: la cola no está."""
    cola_falsa.fallo = fallo
    respuesta = _subir(cliente)
    assert respuesta.status_code == 503
    assert respuesta.json() == DETALLE_503
    assert _facturas() == []
    assert almacen.vacio()


def test_otro_fallo_al_encolar_sigue_siendo_500(monkeypatch, cliente):
    """Solo los fallos de conexión con Redis son un 503: una ``DS_REDIS_URL`` que no es una
    URL es un error de configuración (``ValueError`` de redis-py), como hasta ahora."""
    monkeypatch.setenv("DS_QUEUE_INLINE", "false")
    monkeypatch.setenv("DS_REDIS_URL", "no-es-una-url")
    get_settings.cache_clear()
    assert _subir(cliente).status_code == 500


def test_cola_en_marcha_encola_y_la_factura_queda_recibida(
    redis_caido, cola_falsa, almacen, cliente
):
    respuesta = _subir(cliente)
    assert respuesta.status_code == 201, respuesta.text
    cuerpo = respuesta.json()
    invoice_id = cuerpo["id"]
    clave = f"{invoice_id}/{NOMBRE}"
    assert (cuerpo["job"], cuerpo["estado"]) == ("trabajo-1", models.RECEIVED)
    assert _facturas() == [(invoice_id, models.RECEIVED, clave)]
    assert almacen.objetos() == [clave]
    assert cola_falsa.nombre == get_settings().queue_name
    assert cola_falsa.encolados == [
        ("docustruct.intake.jobs.procesar_factura", (invoice_id,), {"job_timeout": 600})
    ]
    # La conexión sale de DS_REDIS_URL (contraseña, host y puerto incluidos).
    argumentos = cola_falsa.conexion.connection_pool.connection_kwargs
    assert argumentos["password"] == CONTRASENA_REDIS
    assert f"{argumentos['host']}:{argumentos['port']}" == redis_caido


def test_cola_inline_sin_cambios(almacen, cliente, monkeypatch):
    """Con ``DS_QUEUE_INLINE=true`` (el de los tests) no interviene Redis: el trabajo corre en
    la petición y, si falla, la factura queda ``failed`` con su original. No es una cola caída."""

    class ClienteVLMRoto:
        def __init__(self, *args, **kwargs):
            pass

        def extraer(self, imagenes_b64):
            raise RuntimeError("VLM caído")

    monkeypatch.setattr("docustruct.intake.jobs.ClienteVLM", ClienteVLMRoto)
    respuesta = _subir(cliente)
    assert respuesta.status_code == 201, respuesta.text
    cuerpo = respuesta.json()
    clave = f"{cuerpo['id']}/{NOMBRE}"
    assert (cuerpo["job"], cuerpo["estado"]) == ("inline", models.FAILED)
    assert _facturas() == [(cuerpo["id"], models.FAILED, clave)]
    assert almacen.objetos() == [clave]


def test_si_la_fila_no_se_puede_borrar_el_fallo_de_la_bd_gana(
    redis_caido, almacen, cliente, bd_no_borra_facturas, caplog
):
    """La factura se queda guardada y sin trabajo: eso no es un 503 que baste con reintentar."""
    with caplog.at_level(logging.WARNING, logger="docustruct.api.app"):
        respuesta = _subir(cliente)
    assert respuesta.status_code == 500
    [(invoice_id, estado, clave)] = _facturas()
    assert (estado, clave) == (models.RECEIVED, f"{invoice_id}/{NOMBRE}")
    assert almacen.objetos() == [clave]  # el original se conserva con su fila
    registros = _registros_api(caplog)
    assert [r.levelname for r in registros] == ["ERROR"]
    assert "No se puede encolar el procesamiento de la factura" in registros[0].getMessage()


def test_si_el_original_no_se_puede_borrar_avisa_y_sigue_siendo_503(
    redis_caido, s3, cliente, caplog
):
    s3.fallo_borrado = EndpointConnectionError(endpoint_url=URL_CON_CLAVE)
    with caplog.at_level(logging.WARNING, logger="docustruct.api.app"):
        respuesta = _subir(cliente)
    assert respuesta.status_code == 503
    assert respuesta.json() == DETALLE_503
    assert _facturas() == []
    assert len(s3.objetos) == 1  # el huérfano sigue ahí y el log dice de qué factura
    registros = _registros_api(caplog)
    assert [r.levelname for r in registros] == ["ERROR", "WARNING"]
    assert "No se ha podido borrar el original huérfano de la factura" in registros[1].getMessage()
    assert "EndpointConnectionError" in registros[1].getMessage()
    assert "Ana" not in caplog.text
    assert "rustfs" not in caplog.text


def test_encolar_con_redis_caido_es_cola_no_disponible_sin_la_url(redis_caido):
    with pytest.raises(cola.ColaNoDisponible, match=r"\(ConnectionError\)$") as error:
        cola.encolar_procesamiento("abc")
    assert isinstance(error.value.__cause__, errores_redis.ConnectionError)
    assert CONTRASENA_REDIS not in str(error.value)
    assert redis_caido not in str(error.value)


@pytest.mark.skipif(not REDIS_URL_PRUEBAS, reason="sin DS_TEST_REDIS_URL no hay Redis")
def test_con_redis_real_encola_el_trabajo_y_la_factura_queda_recibida(
    monkeypatch, almacen, cliente
):
    """Contra un Redis real, en una cola propia que se borra al terminar: sin worker, el
    trabajo queda encolado con los argumentos del job y la factura, ``received``."""
    from redis import Redis
    from rq import Queue

    nombre_cola = f"docustruct-test-{uuid.uuid4().hex[:12]}"
    monkeypatch.setenv("DS_QUEUE_INLINE", "false")
    monkeypatch.setenv("DS_REDIS_URL", REDIS_URL_PRUEBAS)
    monkeypatch.setenv("DS_QUEUE_NAME", nombre_cola)
    get_settings.cache_clear()
    cola_rq = Queue(nombre_cola, connection=Redis.from_url(REDIS_URL_PRUEBAS))
    try:
        respuesta = _subir(cliente)
        assert respuesta.status_code == 201, respuesta.text
        cuerpo = respuesta.json()
        invoice_id = cuerpo["id"]
        assert cola_rq.job_ids == [cuerpo["job"]]
        trabajo = cola_rq.fetch_job(cuerpo["job"])
        assert trabajo.func_name == "docustruct.intake.jobs.procesar_factura"
        assert tuple(trabajo.args) == (invoice_id,)
        assert trabajo.timeout == 600
        assert _facturas() == [(invoice_id, models.RECEIVED, f"{invoice_id}/{NOMBRE}")]
        assert almacen.objetos() == [f"{invoice_id}/{NOMBRE}"]
    finally:
        cola_rq.empty()
        cola_rq.delete(delete_jobs=True)
