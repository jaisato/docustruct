"""``POST /invoices`` con el almacén de originales caído: 503 y nada a medias.

Antes respondía 500 y dejaba la factura en ``received`` sin ``storage_key``.
Ahora el original se guarda antes que la fila, que se confirma de una vez: con
el almacén caído no queda factura, ni objeto, ni trabajo encolado, y toda
factura guardada tiene ``storage_key``. Si falla la base de datos después de
subir, el original se borra. Los backends son los de ``test_original_almacen``:
el directorio temporal de ``entorno_pruebas`` y el S3 en memoria.
"""

import errno
import logging
from pathlib import Path

import pytest
from botocore.exceptions import EndpointConnectionError, ReadTimeoutError
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from docustruct.api.app import create_app
from docustruct.config import get_settings
from docustruct.db import base as db_base
from docustruct.db import models
from docustruct.intake import storage
from tests.test_original_almacen import NOMBRE, PDF, URL_CON_CLAVE, ClienteS3Falso, error_s3

DETALLE_503 = {"detail": "Almacén de originales no disponible"}


class AlmacenLocal:
    """Backend local (el directorio de ``entorno_pruebas``); se avería negando la escritura."""

    def __init__(self, raiz: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.raiz = raiz
        self.monkeypatch = monkeypatch

    def averiar(self) -> None:
        escribir = Path.write_bytes
        raiz = self.raiz.resolve()

        def escribir_sin_permiso(ruta: Path, datos: bytes) -> int:
            if ruta.is_relative_to(raiz):
                raise PermissionError(13, "Permission denied", str(ruta))
            return escribir(ruta, datos)

        self.monkeypatch.setattr(Path, "write_bytes", escribir_sin_permiso)

    def averiar_a_medias(self) -> None:
        """La escritura crea el fichero, escribe la mitad y falla: el disco se llena (ENOSPC)."""
        escribir = Path.write_bytes
        raiz = self.raiz.resolve()

        def escribir_a_medias(ruta: Path, datos: bytes) -> int:
            if not ruta.is_relative_to(raiz):
                return escribir(ruta, datos)
            escribir(ruta, datos[: len(datos) // 2])
            raise OSError(errno.ENOSPC, "No space left on device", str(ruta))

        self.monkeypatch.setattr(Path, "write_bytes", escribir_a_medias)

    def objetos(self) -> list[str]:
        if not self.raiz.exists():
            return []
        return sorted(str(p.relative_to(self.raiz)) for p in self.raiz.rglob("*") if p.is_file())

    def vacio(self) -> bool:
        """Ni ficheros ni directorios de factura: una subida fallida no deja rastro."""
        return not self.raiz.exists() or not any(self.raiz.iterdir())


class AlmacenS3:
    """Backend S3 en memoria; se avería sin respuesta del servidor (conexión)."""

    def __init__(self, cliente: ClienteS3Falso) -> None:
        self.cliente = cliente

    def averiar(self) -> None:
        self.cliente.fallo_head = EndpointConnectionError(endpoint_url=URL_CON_CLAVE)

    def objetos(self) -> list[str]:
        return sorted(clave for _, clave in self.cliente.objetos)

    def vacio(self) -> bool:
        return not self.cliente.objetos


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
def encolados(monkeypatch) -> list[str]:
    """Facturas que la subida llega a encolar (ninguna si falla antes)."""
    trabajos: list[str] = []

    def encolar(invoice_id: str) -> str:
        trabajos.append(invoice_id)
        return "sin-cola"

    monkeypatch.setattr("docustruct.intake.queue.encolar_procesamiento", encolar)
    return trabajos


@pytest.fixture
def cliente(encolados, token_api):
    """TestClient autenticado que devuelve el 500 en lugar de relanzar la excepción."""
    with TestClient(
        create_app(),
        headers={"Authorization": f"Bearer {token_api}"},
        raise_server_exceptions=False,
    ) as cliente:
        yield cliente


@pytest.fixture
def bd_rechaza_facturas():
    """La base de datos falla al insertar una factura: el commit de la subida no llega."""

    def fallar(sesion, contexto, instancias):
        if any(isinstance(objeto, models.Invoice) for objeto in sesion.new):
            raise OperationalError("INSERT", {}, Exception("BD caída"))

    event.listen(Session, "before_flush", fallar)
    yield
    event.remove(Session, "before_flush", fallar)


def _subir(cliente: TestClient):
    return cliente.post("/invoices", files={"file": (NOMBRE, PDF, "application/pdf")})


def _facturas() -> list[tuple[str, str, str | None]]:
    """``(id, estado, storage_key)`` de todas las facturas guardadas."""
    with db_base.crear_sesion() as sesion:
        filas = sesion.execute(
            select(models.Invoice.id, models.Invoice.status, models.Invoice.storage_key)
        ).all()
    return [tuple(fila) for fila in filas]


def _codigo(fallo: Exception) -> str:
    return fallo.response["Error"]["Code"]


def test_almacen_en_marcha_guarda_la_clave_y_encola(almacen, cliente, encolados):
    respuesta = _subir(cliente)
    assert respuesta.status_code == 201, respuesta.text
    invoice_id = respuesta.json()["id"]
    clave = f"{invoice_id}/{NOMBRE}"
    assert _facturas() == [(invoice_id, models.RECEIVED, clave)]  # sin cola, se queda recibida
    assert encolados == [invoice_id]
    assert almacen.objetos() == [clave]
    assert cliente.get(f"/invoices/{invoice_id}/file").content == PDF


def test_almacen_caido_da_503_sin_factura_ni_trabajo_ni_objeto(
    almacen, cliente, encolados, caplog
):
    almacen.averiar()
    with caplog.at_level(logging.WARNING, logger="docustruct.api.app"):
        respuesta = _subir(cliente)
    assert respuesta.status_code == 503
    assert respuesta.json() == DETALLE_503
    assert _facturas() == []
    assert encolados == []
    assert almacen.vacio()
    registros = [r for r in caplog.records if r.name == "docustruct.api.app"]
    assert [r.levelname for r in registros] == ["ERROR"]
    assert "No se puede guardar el original de la factura" in registros[0].getMessage()
    assert "Ana" not in caplog.text  # ni la clave ni el nombre del fichero
    assert "rustfs" not in caplog.text


def test_fallo_de_la_bd_tras_subir_borra_el_original(
    almacen, cliente, encolados, bd_rechaza_facturas
):
    respuesta = _subir(cliente)
    assert respuesta.status_code == 500  # el fallo de la base de datos sigue siendo un 500
    assert _facturas() == []
    assert encolados == []
    assert almacen.vacio()


def test_borrado_fallido_no_tapa_el_fallo_de_la_bd(s3, cliente, bd_rechaza_facturas, caplog):
    s3.fallo_borrado = EndpointConnectionError(endpoint_url=URL_CON_CLAVE)
    with caplog.at_level(logging.WARNING, logger="docustruct.api.app"):
        respuesta = _subir(cliente)
    assert respuesta.status_code == 500
    assert _facturas() == []
    assert len(s3.objetos) == 1  # el huérfano sigue ahí y el log dice de qué factura
    avisos = [r for r in caplog.records if r.name == "docustruct.api.app"]
    assert [r.levelname for r in avisos] == ["WARNING"]
    assert "No se ha podido borrar el original huérfano de la factura" in avisos[0].getMessage()
    assert "EndpointConnectionError" in avisos[0].getMessage()
    assert "Ana" not in caplog.text
    assert "rustfs" not in caplog.text


def test_s3_bucket_que_falta_se_crea_una_vez(s3, cliente):
    assert _subir(cliente).status_code == 201
    assert s3.buckets == {get_settings().s3_bucket}
    assert _subir(cliente).status_code == 201
    assert s3.creaciones == 1  # la segunda vez head_bucket ya lo encuentra
    assert len(s3.objetos) == 2


@pytest.mark.parametrize(
    "fallo",
    [
        error_s3("AccessDenied", 403, "HeadBucket"),
        error_s3("InvalidAccessKeyId", 403, "HeadBucket"),
        error_s3("301", 301, "HeadBucket"),  # en AWS, bucket de otra región
        error_s3("InternalError", 500, "HeadBucket"),
    ],
    ids=_codigo,
)
def test_s3_bucket_sin_acceso_da_503_sin_intentar_crearlo(s3, cliente, fallo):
    """Solo un 404 es un bucket que falta; crear el bucket no arreglaría lo demás."""
    s3.fallo_head = fallo
    respuesta = _subir(cliente)
    assert respuesta.status_code == 503
    assert respuesta.json() == DETALLE_503
    assert s3.creaciones == 0
    assert _facturas() == []
    assert not s3.objetos


@pytest.mark.parametrize("codigo", sorted(storage._BUCKET_YA_EXISTE))
def test_s3_otra_subida_creo_el_bucket_antes(s3, cliente, codigo):
    """La carrera entre dos primeras subidas no es un error: se sigue con la subida."""
    s3.fallo_creacion = error_s3(codigo, 409, "CreateBucket")
    respuesta = _subir(cliente)
    assert respuesta.status_code == 201, respuesta.text
    assert s3.creaciones == 1
    assert list(s3.objetos) == [
        (get_settings().s3_bucket, f"{respuesta.json()['id']}/{NOMBRE}")
    ]


@pytest.mark.parametrize(
    ("paso", "fallo"),
    [
        ("fallo_creacion", error_s3("AccessDenied", 403, "CreateBucket")),
        ("fallo_put", error_s3("AccessDenied", 403, "PutObject")),
        ("fallo_put", error_s3("SlowDown", 503, "PutObject")),
        ("fallo_put", EndpointConnectionError(endpoint_url=URL_CON_CLAVE)),
    ],
    ids=["crear-sin-permiso", "subir-sin-permiso", "subir-slowdown", "subir-sin-conexion"],
)
def test_s3_subida_rechazada_da_503_sin_factura(s3, cliente, paso, fallo):
    setattr(s3, paso, fallo)
    respuesta = _subir(cliente)
    assert respuesta.status_code == 503
    assert respuesta.json() == DETALLE_503
    assert _facturas() == []
    assert not s3.objetos


def test_s3_subida_ambigua_borra_el_objeto_y_da_503(s3, cliente, encolados):
    """El servidor guardó el objeto pero la respuesta no llegó: sin fila sería un huérfano."""
    s3.fallo_put_tras_guardar = ReadTimeoutError(endpoint_url=URL_CON_CLAVE)
    respuesta = _subir(cliente)
    assert respuesta.status_code == 503
    assert respuesta.json() == DETALLE_503
    assert _facturas() == []
    assert encolados == []
    assert not s3.objetos  # la clave se ha borrado antes de responder
    assert len(s3.intentos_de_borrado) == 1
    assert s3.intentos_de_borrado[0].endswith(f"/{NOMBRE}")


@pytest.mark.parametrize(
    "paso",
    ["fallo_head", "fallo_creacion"],
    ids=["bucket-inalcanzable", "crear-bucket-sin-conexion"],
)
def test_s3_no_intenta_borrar_si_falla_antes_de_subir(s3, cliente, paso):
    """Antes de put_object no se ha enviado nada: otra ronda de reintentos sería para nada."""
    setattr(s3, paso, EndpointConnectionError(endpoint_url=URL_CON_CLAVE))
    assert _subir(cliente).status_code == 503
    assert s3.intentos_de_borrado == []


def test_s3_si_el_objeto_de_la_subida_fallida_no_se_puede_borrar_avisa(s3, cliente, caplog):
    s3.fallo_put_tras_guardar = ReadTimeoutError(endpoint_url=URL_CON_CLAVE)
    s3.fallo_borrado = EndpointConnectionError(endpoint_url=URL_CON_CLAVE)
    with caplog.at_level(logging.WARNING, logger="docustruct.intake.storage"):
        respuesta = _subir(cliente)
    assert respuesta.status_code == 503  # el fallo que se responde es el de la subida
    assert _facturas() == []
    assert len(s3.objetos) == 1  # el huérfano sigue ahí y el log dice de qué factura
    avisos = [r for r in caplog.records if r.name == "docustruct.intake.storage"]
    assert [r.levelname for r in avisos] == ["WARNING"]
    mensaje = avisos[0].getMessage()
    assert "No se ha podido borrar el original de la subida fallida de la factura" in mensaje
    assert mensaje.endswith("EndpointConnectionError")
    assert "Ana" not in caplog.text
    assert "rustfs" not in caplog.text


def test_guardar_original_local_sin_permiso_es_almacen_no_disponible(tmp_path, monkeypatch):
    almacen = AlmacenLocal(tmp_path / "originales", monkeypatch)
    almacen.averiar()
    with pytest.raises(storage.AlmacenNoDisponible, match="PermissionError") as error:
        storage.guardar_original("abc", NOMBRE, PDF)
    assert "Ana" not in str(error.value)
    assert almacen.vacio()  # tampoco queda el directorio de la factura


def test_borrar_original_local_quita_el_fichero_y_su_directorio(tmp_path):
    clave = storage.guardar_original("abc", NOMBRE, PDF)
    storage.borrar_original(clave)
    raiz = tmp_path / "originales"
    assert raiz.is_dir()  # el directorio raíz del almacén no se toca
    assert not any(raiz.iterdir())


def test_borrar_original_inexistente_no_falla(almacen):
    storage.borrar_original("abc/no-existe.pdf")


def test_borrar_original_local_fuera_del_directorio_sigue_siendo_value_error():
    with pytest.raises(ValueError):
        storage.borrar_original("../fuera.pdf")


def test_borrar_original_con_el_almacen_caido_es_almacen_no_disponible(s3):
    s3.fallo_borrado = EndpointConnectionError(endpoint_url=URL_CON_CLAVE)
    with pytest.raises(storage.AlmacenNoDisponible, match="EndpointConnectionError") as error:
        storage.borrar_original(f"abc/{NOMBRE}")
    assert "Ana" not in str(error.value)


def test_guardar_original_local_a_medias_no_deja_ni_fichero_ni_directorio(tmp_path, monkeypatch):
    """La escritura crea el fichero y falla después (disco lleno): se borra lo escrito.

    Antes solo se intentaba quitar el directorio, que con el fichero parcial dentro
    no está vacío, y el original a medias se quedaba en disco sin fila que lo
    referenciase.
    """
    almacen = AlmacenLocal(tmp_path / "originales", monkeypatch)
    almacen.averiar_a_medias()
    with pytest.raises(storage.AlmacenNoDisponible, match="OSError") as error:
        storage.guardar_original("abc", NOMBRE, PDF)
    assert "Ana" not in str(error.value)
    assert not (tmp_path / "originales" / "abc").exists()  # ni el fichero ni el directorio
    assert almacen.vacio()


def test_subida_local_con_el_disco_lleno_da_503_sin_dejar_nada(
    tmp_path, monkeypatch, cliente, encolados
):
    almacen = AlmacenLocal(tmp_path / "originales", monkeypatch)
    almacen.averiar_a_medias()
    respuesta = _subir(cliente)
    assert respuesta.status_code == 503
    assert respuesta.json() == DETALLE_503
    assert _facturas() == []
    assert encolados == []
    assert almacen.vacio()


def test_guardar_original_local_escribe_en_un_temporal_y_no_lo_deja(tmp_path):
    """Nunca hay un original a medias bajo su nombre: se escribe aparte y se renombra encima."""
    clave = storage.guardar_original("abc", NOMBRE, PDF)
    directorio = tmp_path / "originales" / "abc"
    assert [ruta.name for ruta in directorio.iterdir()] == [NOMBRE]
    assert storage.leer_original(clave) == PDF


def test_si_el_parcial_no_se_puede_borrar_avisa_sin_la_clave(tmp_path, monkeypatch, caplog):
    almacen = AlmacenLocal(tmp_path / "originales", monkeypatch)
    almacen.averiar_a_medias()
    raiz = almacen.raiz.resolve()
    borrar = Path.unlink

    def no_borrar(ruta: Path, missing_ok: bool = False) -> None:
        if ruta.is_relative_to(raiz):
            raise PermissionError(errno.EACCES, "Permission denied", str(ruta))
        borrar(ruta, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", no_borrar)
    with (
        caplog.at_level(logging.WARNING, logger="docustruct.intake.storage"),
        pytest.raises(storage.AlmacenNoDisponible, match="OSError"),
    ):
        storage.guardar_original("abc", NOMBRE, PDF)
    avisos = [r for r in caplog.records if r.name == "docustruct.intake.storage"]
    assert [r.levelname for r in avisos] == ["WARNING"]
    assert "No se ha podido borrar el original a medio escribir de la factura abc" in avisos[
        0
    ].getMessage()
    assert "PermissionError" in avisos[0].getMessage()
    assert "Ana" not in caplog.text
    assert "parcial" not in caplog.text  # tampoco la ruta del temporal
