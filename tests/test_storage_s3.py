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
    monkeypatch.setenv("DS_STORAGE_BACKEND", "minio")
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
    with pytest.raises(excepciones.ClientError) as error:
        storage.leer_original("factura-1/no-existe.pdf")
    assert error.value.response["Error"]["Code"] == "NoSuchKey"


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
