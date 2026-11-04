"""Backend S3 contra un almacén real: el RustFS del compose u otro compatible con S3.

Opcional: se salta salvo que ``DS_TEST_S3_ENDPOINT`` apunte al endpoint. Las
credenciales son las de la aplicación (``DS_S3_ACCESS_KEY`` y
``DS_S3_SECRET_KEY``, del entorno o del ``.env``). Cada test usa un bucket
propio y lo borra al terminar::

    docker compose up -d --wait rustfs
    DS_TEST_S3_ENDPOINT=http://localhost:9002 pytest tests/test_storage_s3.py
"""

import copy
import os
import socket
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from docustruct.api.app import create_app
from docustruct.config import get_settings
from docustruct.extract.vlm import ResultadoVLM
from docustruct.intake import storage
from docustruct.synth.render import factura_a_pdf

ENDPOINT = os.environ.get("DS_TEST_S3_ENDPOINT")

pytestmark = pytest.mark.skipif(not ENDPOINT, reason="sin DS_TEST_S3_ENDPOINT no hay almacén S3")


@pytest.fixture
def ajustes_s3(entorno_pruebas, monkeypatch):
    """Ajustes reales con el backend S3 y un bucket de usar y tirar."""
    pytest.importorskip("boto3")
    monkeypatch.setenv("DS_STORAGE_BACKEND", "s3")
    monkeypatch.setenv("DS_S3_ENDPOINT", ENDPOINT)
    monkeypatch.setenv("DS_S3_BUCKET", f"docustruct-test-{uuid.uuid4().hex[:12]}")
    get_settings.cache_clear()
    ajustes = get_settings()
    yield ajustes
    cliente = storage._cliente_s3(ajustes)
    try:
        objetos = cliente.list_objects_v2(Bucket=ajustes.s3_bucket).get("Contents", [])
    except cliente.exceptions.NoSuchBucket:
        return
    for objeto in objetos:
        cliente.delete_object(Bucket=ajustes.s3_bucket, Key=objeto["Key"])
    cliente.delete_bucket(Bucket=ajustes.s3_bucket)


def test_crea_el_bucket_guarda_y_lee(ajustes_s3):
    # El bucket aún no existe: guardar_original lo crea antes de subir.
    clave = storage.guardar_original("factura-1", "../tmp/factura española.pdf", b"%PDF-1")
    assert clave == "factura-1/factura española.pdf"
    assert storage.leer_original(clave) == b"%PDF-1"
    # Con el bucket ya creado, la segunda subida pasa por head_bucket sin recrearlo.
    otra = storage.guardar_original("factura-2", "ticket.png", b"\x89PNG")
    assert storage.leer_original(otra) == b"\x89PNG"
    assert storage.leer_original(clave) == b"%PDF-1"


def test_clave_inexistente_da_nosuchkey(ajustes_s3):
    excepciones = pytest.importorskip("botocore.exceptions")
    storage.guardar_original("factura-1", "f.pdf", b"%PDF-1")
    with pytest.raises(storage.OriginalNoEncontrado) as error:
        storage.leer_original("factura-1/no-existe.pdf")
    causa = error.value.__cause__
    assert isinstance(causa, excepciones.ClientError)
    assert causa.response["Error"]["Code"] == "NoSuchKey"


def test_api_guarda_procesa_y_sirve_el_original(
    ajustes_s3, monkeypatch, tmp_path, factura_valida, token_api
):
    """La API guarda en S3, el job lee de allí (cola inline) y /file lo devuelve."""

    class ClienteVLMFalso:
        def __init__(self, *args, **kwargs):
            pass

        def extraer(self, imagenes_b64):
            return ResultadoVLM(
                factura=copy.deepcopy(factura_valida),
                respuestas_crudas=["{}"],
                intentos=1,
                modelo="vlm-falso",
            )

    monkeypatch.setattr("docustruct.intake.jobs.ClienteVLM", ClienteVLMFalso)
    pdf = factura_a_pdf(factura_valida, tmp_path / "subida.pdf").read_bytes()
    with TestClient(create_app(), headers={"Authorization": f"Bearer {token_api}"}) as cliente:
        respuesta = cliente.post(
            "/invoices", files={"file": ("factura.pdf", pdf, "application/pdf")}
        )
        assert respuesta.status_code == 201, respuesta.text
        cuerpo = respuesta.json()
        assert cuerpo["estado"] == "auto_approved", cliente.get(f"/invoices/{cuerpo['id']}").json()
        original = cliente.get(f"/invoices/{cuerpo['id']}/file")
    assert original.status_code == 200
    assert original.content == pdf
    assert not (tmp_path / "originales").exists()  # nada en el filesystem local


@pytest.fixture
def cliente_sin_cola(ajustes_s3, monkeypatch, token_api):
    """TestClient contra el almacén real; las subidas no encolan el procesado."""
    monkeypatch.setattr(
        "docustruct.intake.queue.encolar_procesamiento", lambda invoice_id: "sin-cola"
    )
    with TestClient(create_app(), headers={"Authorization": f"Bearer {token_api}"}) as cliente:
        yield cliente


def _subir_pdf(cliente) -> str:
    respuesta = cliente.post(
        "/invoices", files={"file": ("factura.pdf", b"%PDF-1.7 original", "application/pdf")}
    )
    assert respuesta.status_code == 201, respuesta.text
    invoice_id = respuesta.json()["id"]
    assert cliente.get(f"/invoices/{invoice_id}/file").status_code == 200
    return invoice_id


def test_api_original_borrado_del_almacen_da_404(ajustes_s3, cliente_sin_cola):
    invoice_id = _subir_pdf(cliente_sin_cola)
    storage._cliente_s3(ajustes_s3).delete_object(
        Bucket=ajustes_s3.s3_bucket, Key=f"{invoice_id}/factura.pdf"
    )
    respuesta = cliente_sin_cola.get(f"/invoices/{invoice_id}/file")
    assert respuesta.status_code == 404
    assert respuesta.json() == {"detail": "El original de la factura no está en el almacén"}


# Ni un bucket que no existe (NoSuchBucket, también un 404) ni unas credenciales
# malas son un original que falta: el almacén no está disponible.
@pytest.mark.parametrize(
    ("variable", "valor"),
    [
        ("DS_S3_BUCKET", f"docustruct-test-sin-crear-{uuid.uuid4().hex[:12]}"),
        ("DS_S3_SECRET_KEY", "clave-secreta-incorrecta"),
        ("DS_S3_ACCESS_KEY", "usuario-inexistente"),
    ],
    ids=["bucket-inexistente", "clave-secreta-incorrecta", "usuario-inexistente"],
)
def test_api_almacen_mal_configurado_da_503_y_no_404(
    cliente_sin_cola, monkeypatch, variable, valor
):
    invoice_id = _subir_pdf(cliente_sin_cola)
    monkeypatch.setenv(variable, valor)
    get_settings.cache_clear()
    respuesta = cliente_sin_cola.get(f"/invoices/{invoice_id}/file")
    assert respuesta.status_code == 503
    assert respuesta.json() == {"detail": "Almacén de originales no disponible"}


def test_api_subida_con_el_almacen_inalcanzable_da_503_y_no_deja_factura(
    ajustes_s3, cliente_sin_cola, monkeypatch
):
    """Tras una subida que llegó al almacén, el endpoint pasa a un puerto cerrado."""
    primera = _subir_pdf(cliente_sin_cola)
    with socket.socket() as sonda:  # puerto de loopback en el que no escucha nadie
        sonda.bind(("127.0.0.1", 0))
        puerto = sonda.getsockname()[1]
    monkeypatch.setenv("DS_S3_ENDPOINT", f"http://127.0.0.1:{puerto}")
    get_settings.cache_clear()
    inicio = time.monotonic()
    respuesta = cliente_sin_cola.post(
        "/invoices", files={"file": ("factura.pdf", b"%PDF-1.7 segunda", "application/pdf")}
    )
    transcurrido = time.monotonic() - inicio
    assert respuesta.status_code == 503, respuesta.text
    assert respuesta.json() == {"detail": "Almacén de originales no disponible"}
    assert transcurrido < 10  # tres intentos rechazados al instante y sus esperas
    listado = cliente_sin_cola.get("/invoices").json()
    assert [factura["id"] for factura in listado["items"]] == [primera]
    # De vuelta al almacén real: el original de la primera sigue ahí y es el único objeto.
    monkeypatch.setenv("DS_S3_ENDPOINT", ENDPOINT)
    get_settings.cache_clear()
    assert cliente_sin_cola.get(f"/invoices/{primera}/file").status_code == 200
    objetos = storage._cliente_s3(ajustes_s3).list_objects_v2(Bucket=ajustes_s3.s3_bucket)
    assert [objeto["Key"] for objeto in objetos.get("Contents", [])] == [f"{primera}/factura.pdf"]
