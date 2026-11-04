"""El original con los dos backends: 200, 404 si falta y 503 si falla el almacén.

Cubre ``GET /invoices/{id}/file`` y ``storage.leer_original``. El backend local
usa el directorio temporal de ``entorno_pruebas``; el S3, un cliente en memoria
(``ClienteS3Falso``) que lanza las excepciones reales de botocore, sin red. Las
subidas guardan el original pero no encolan el procesado, que aquí no interviene.
"""

import io
import logging
from pathlib import Path

import pytest
from botocore.exceptions import (
    ClientError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
    ResponseStreamingError,
)
from fastapi.testclient import TestClient

from docustruct.api.app import create_app
from docustruct.config import get_settings
from docustruct.db import base as db_base
from docustruct.db import models
from docustruct.intake import storage

PDF = b"%PDF-1.7\n% original de prueba\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
#: La clave del objeto lleva el nombre del fichero: ni uno ni otro deben salir en el log.
NOMBRE = "factura de Ana Pérez.pdf"
URL_CON_CLAVE = "http://rustfs:9000/docustruct/abc/factura%20de%20Ana%20P%C3%A9rez.pdf"


def error_s3(codigo: str, estado: int, operacion: str = "GetObject") -> ClientError:
    """``ClientError`` como el que lanza boto3 cuando S3 responde con un error."""
    respuesta = {
        "Error": {"Code": codigo, "Message": f"mensaje del servidor sobre {NOMBRE}"},
        "ResponseMetadata": {"HTTPStatusCode": estado},
    }
    return ClientError(respuesta, operacion)


def _id_fallo(fallo: Exception) -> str:
    """Id del caso: el código S3 o, sin respuesta del servidor, la clase de botocore."""
    if isinstance(fallo, ClientError):
        return fallo.response["Error"]["Code"]
    return type(fallo).__name__


class ClienteS3Falso:
    """Las llamadas de boto3 que hace ``storage``, en memoria y con fallos a demanda."""

    def __init__(self) -> None:
        self.buckets: set[str] = set()
        self.objetos: dict[tuple[str, str], bytes] = {}
        #: Excepción que lanza ``get_object`` en lugar de leer.
        self.fallo: Exception | None = None
        #: Excepciones que lanzan ``head_bucket``, ``create_bucket``, ``put_object`` y
        #: ``delete_object`` en lugar de operar (subidas y limpieza a medias).
        self.fallo_head: Exception | None = None
        self.fallo_creacion: Exception | None = None
        self.fallo_put: Exception | None = None
        self.fallo_borrado: Exception | None = None
        #: Excepción que lanza ``put_object`` después de guardar el objeto: el servidor
        #: lo tiene, pero la respuesta se perdió o se agotó la espera (fallo ambiguo).
        self.fallo_put_tras_guardar: Exception | None = None
        #: Veces que se ha intentado crear el bucket y claves que se ha intentado borrar.
        self.creaciones = 0
        self.intentos_de_borrado: list[str] = []

    def head_bucket(self, Bucket: str) -> dict:
        if self.fallo_head is not None:
            raise self.fallo_head
        if Bucket not in self.buckets:
            raise error_s3("404", 404, "HeadBucket")
        return {}

    def create_bucket(self, Bucket: str) -> dict:
        self.creaciones += 1
        if self.fallo_creacion is not None:
            raise self.fallo_creacion
        self.buckets.add(Bucket)
        return {}

    def put_object(self, Bucket: str, Key: str, Body: bytes) -> dict:
        if self.fallo_put is not None:
            raise self.fallo_put
        self.objetos[(Bucket, Key)] = Body
        if self.fallo_put_tras_guardar is not None:
            raise self.fallo_put_tras_guardar
        return {}

    def get_object(self, Bucket: str, Key: str) -> dict:
        if self.fallo is not None:
            raise self.fallo
        if Bucket not in self.buckets:
            raise error_s3("NoSuchBucket", 404)
        if (Bucket, Key) not in self.objetos:
            raise error_s3("NoSuchKey", 404)
        return {"Body": io.BytesIO(self.objetos[(Bucket, Key)])}

    def delete_object(self, Bucket: str, Key: str) -> dict:
        self.intentos_de_borrado.append(Key)
        if self.fallo_borrado is not None:
            raise self.fallo_borrado
        self.objetos.pop((Bucket, Key), None)  # 204 también si la clave no existe
        return {}


class AlmacenLocal:
    """Backend local: borra el fichero o niega el permiso de lectura."""

    def __init__(self, raiz: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.raiz = raiz
        self.monkeypatch = monkeypatch

    def borrar(self, clave: str) -> None:
        (self.raiz / clave).unlink()

    def averiar(self) -> None:
        leer = Path.read_bytes
        raiz = self.raiz.resolve()

        def leer_sin_permiso(ruta: Path) -> bytes:
            if ruta.is_relative_to(raiz):
                raise PermissionError(13, "Permission denied", str(ruta))
            return leer(ruta)

        self.monkeypatch.setattr(Path, "read_bytes", leer_sin_permiso)


class AlmacenS3:
    """Backend S3 en memoria: borra el objeto o rechaza las credenciales."""

    def __init__(self, cliente: ClienteS3Falso) -> None:
        self.cliente = cliente

    def borrar(self, clave: str) -> None:
        del self.cliente.objetos[(get_settings().s3_bucket, clave)]

    def averiar(self) -> None:
        self.cliente.fallo = error_s3("InvalidAccessKeyId", 403)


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
    """Backend de cada test: el directorio de ``entorno_pruebas`` o el S3 en memoria."""
    if request.param == "s3":
        return AlmacenS3(request.getfixturevalue("s3"))
    return AlmacenLocal(tmp_path / "originales", monkeypatch)


@pytest.fixture
def cliente(monkeypatch, token_api):
    """TestClient autenticado; las subidas no encolan el procesado."""
    monkeypatch.setattr(
        "docustruct.intake.queue.encolar_procesamiento", lambda invoice_id: "sin-cola"
    )
    with TestClient(create_app(), headers={"Authorization": f"Bearer {token_api}"}) as cliente:
        yield cliente


def _subir(cliente: TestClient, datos: bytes) -> str:
    respuesta = cliente.post(
        "/invoices", files={"file": (NOMBRE, datos, "application/octet-stream")}
    )
    assert respuesta.status_code == 201, respuesta.text
    return respuesta.json()["id"]


def _clave(invoice_id: str) -> str:
    with db_base.crear_sesion() as sesion:
        return sesion.get(models.Invoice, invoice_id).storage_key


def _factura_con_clave(clave: str) -> str:
    """Factura guardada directamente con ``clave`` como ``storage_key``."""
    with db_base.crear_sesion() as sesion:
        factura_db = models.Invoice(
            filename="f.pdf", content_type="application/pdf", storage_key=clave
        )
        sesion.add(factura_db)
        sesion.commit()
        return factura_db.id


@pytest.mark.parametrize(
    ("datos", "tipo"), [(PDF, "application/pdf"), (PNG, "image/png")], ids=["pdf", "png"]
)
def test_original_presente_da_200_con_su_tipo(almacen, cliente, datos, tipo):
    invoice_id = _subir(cliente, datos)
    respuesta = cliente.get(f"/invoices/{invoice_id}/file")
    assert respuesta.status_code == 200
    assert respuesta.headers["content-type"] == tipo
    assert respuesta.content == datos


def test_original_ausente_da_404(almacen, cliente, caplog):
    invoice_id = _subir(cliente, PDF)
    almacen.borrar(_clave(invoice_id))
    with caplog.at_level(logging.WARNING, logger="docustruct.api.app"):
        respuesta = cliente.get(f"/invoices/{invoice_id}/file")
    assert respuesta.status_code == 404
    assert respuesta.json() == {"detail": "El original de la factura no está en el almacén"}
    assert invoice_id in caplog.text
    assert "Ana" not in caplog.text  # ni la clave ni el nombre del fichero


def test_fallo_del_almacen_da_503_y_no_404(almacen, cliente, caplog):
    invoice_id = _subir(cliente, PDF)
    almacen.averiar()
    with caplog.at_level(logging.WARNING, logger="docustruct.api.app"):
        respuesta = cliente.get(f"/invoices/{invoice_id}/file")
    assert respuesta.status_code == 503
    assert respuesta.json() == {"detail": "Almacén de originales no disponible"}
    niveles = [r.levelname for r in caplog.records if r.name == "docustruct.api.app"]
    assert niveles == ["ERROR"]
    assert invoice_id in caplog.text
    assert "Ana" not in caplog.text


def test_clave_local_fuera_del_directorio_sigue_dando_404(cliente):
    invoice_id = _factura_con_clave("../fuera.pdf")
    assert cliente.get(f"/invoices/{invoice_id}/file").status_code == 404


def test_endpoint_s3_mal_configurado_da_503_y_no_404(monkeypatch, cliente):
    # boto3 rechaza el endpoint sin esquema con un ValueError, que antes acababa en 404.
    monkeypatch.setenv("DS_STORAGE_BACKEND", "s3")
    monkeypatch.setenv("DS_S3_ACCESS_KEY", "pruebas")
    monkeypatch.setenv("DS_S3_SECRET_KEY", "pruebas-secreta")
    monkeypatch.setenv("DS_S3_ENDPOINT", "localhost:9002")
    get_settings.cache_clear()
    invoice_id = _factura_con_clave(f"abc/{NOMBRE}")
    respuesta = cliente.get(f"/invoices/{invoice_id}/file")
    assert respuesta.status_code == 503


@pytest.mark.parametrize(
    "fallo",
    [
        error_s3("NoSuchKey", 404),
        # Sin cuerpo XML (como en HEAD), botocore deja el estado HTTP como código.
        error_s3("404", 404),
        error_s3("NotFound", 404),
    ],
    ids=_id_fallo,
)
def test_s3_objeto_que_falta_es_original_no_encontrado(s3, fallo):
    s3.fallo = fallo
    with pytest.raises(storage.OriginalNoEncontrado) as error:
        storage.leer_original(f"abc/{NOMBRE}")
    assert error.value.__cause__ is fallo
    assert "Ana" not in str(error.value)


@pytest.mark.parametrize(
    "fallo",
    [
        error_s3("NoSuchBucket", 404),  # también 404, pero falta el bucket, no el original
        error_s3("InvalidAccessKeyId", 403),
        error_s3("SignatureDoesNotMatch", 403),
        error_s3("AccessDenied", 403),
        error_s3("InternalError", 500),
        error_s3("SlowDown", 503),
        EndpointConnectionError(endpoint_url=URL_CON_CLAVE),
        ConnectTimeoutError(endpoint_url=URL_CON_CLAVE),
        ReadTimeoutError(endpoint_url=URL_CON_CLAVE),
    ],
    ids=_id_fallo,
)
def test_s3_otros_fallos_son_almacen_no_disponible(s3, fallo):
    s3.fallo = fallo
    with pytest.raises(storage.AlmacenNoDisponible) as error:
        storage.leer_original(f"abc/{NOMBRE}")
    assert error.value.__cause__ is fallo
    assert "Ana" not in str(error.value)
    assert "rustfs" not in str(error.value)


def test_s3_cuerpo_cortado_es_almacen_no_disponible(s3, monkeypatch):
    class CuerpoCortado:
        def read(self) -> bytes:
            raise ResponseStreamingError(error=ConnectionResetError("conexión cerrada"))

    monkeypatch.setattr(s3, "get_object", lambda Bucket, Key: {"Body": CuerpoCortado()})
    with pytest.raises(storage.AlmacenNoDisponible, match="ResponseStreamingError"):
        storage.leer_original(f"abc/{NOMBRE}")


def test_s3_endpoint_no_valido_es_almacen_no_disponible(monkeypatch):
    monkeypatch.setenv("DS_STORAGE_BACKEND", "s3")
    monkeypatch.setenv("DS_S3_ACCESS_KEY", "pruebas")
    monkeypatch.setenv("DS_S3_SECRET_KEY", "pruebas-secreta")
    monkeypatch.setenv("DS_S3_ENDPOINT", "localhost:9002")
    get_settings.cache_clear()
    with pytest.raises(storage.AlmacenNoDisponible, match="DS_S3_ENDPOINT"):
        storage.leer_original(f"abc/{NOMBRE}")


def test_local_fichero_inexistente_es_original_no_encontrado():
    with pytest.raises(storage.OriginalNoEncontrado) as error:
        storage.leer_original(f"abc/{NOMBRE}")
    assert isinstance(error.value.__cause__, FileNotFoundError)
    assert "Ana" not in str(error.value)


def test_local_sin_permiso_es_almacen_no_disponible(tmp_path, monkeypatch):
    clave = storage.guardar_original("abc", NOMBRE, PDF)
    AlmacenLocal(tmp_path / "originales", monkeypatch).averiar()
    with pytest.raises(storage.AlmacenNoDisponible, match="PermissionError") as error:
        storage.leer_original(clave)
    assert "Ana" not in str(error.value)
