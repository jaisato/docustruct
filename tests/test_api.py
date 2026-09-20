"""Tests de la API con TestClient y extractor VLM mockeado (sin red ni GPU)."""

import copy
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from docustruct.api.app import create_app
from docustruct.config import get_settings
from docustruct.extract.vlm import ResultadoVLM
from docustruct.synth.render import factura_a_pdf


@pytest.fixture
def pdf_factura(tmp_path, factura_valida) -> bytes:
    return factura_a_pdf(factura_valida, tmp_path / "subida.pdf").read_bytes()


@pytest.fixture
def cliente_api(monkeypatch, factura_valida):
    """TestClient con el extractor VLM sustituido por un doble determinista."""

    class ClienteVLMFalso:
        def __init__(self, *args, **kwargs):
            pass

        def extraer(self, imagenes_b64):
            return ResultadoVLM(
                factura=copy.deepcopy(factura_valida),
                respuestas_crudas=["{...respuesta simulada...}"],
                intentos=1,
                modelo="vlm-falso",
            )

    monkeypatch.setattr("docustruct.intake.jobs.ClienteVLM", ClienteVLMFalso)
    with TestClient(create_app()) as cliente:
        yield cliente


def _subir(cliente_api, pdf_factura) -> dict:
    respuesta = cliente_api.post(
        "/invoices", files={"file": ("factura.pdf", pdf_factura, "application/pdf")}
    )
    assert respuesta.status_code == 201, respuesta.text
    return respuesta.json()


def test_health(cliente_api):
    datos = cliente_api.get("/health").json()
    assert datos["status"] == "ok"
    assert datos["schema_version"]


def test_subida_procesa_y_auto_aprueba(cliente_api, pdf_factura, factura_valida):
    creada = _subir(cliente_api, pdf_factura)
    assert creada["job"] == "inline"
    assert creada["estado"] == "auto_approved"

    detalle = cliente_api.get(f"/invoices/{creada['id']}").json()
    extraccion = detalle["extraccion"]
    assert extraccion["factura"]["numero_factura"] == factura_valida.numero_factura
    assert extraccion["validacion"]["ok"] is True
    assert extraccion["confianza"]["decision"] == "auto_approve"
    assert extraccion["modelo"] == "vlm-falso"


def test_umbral_estricto_manda_a_revision(monkeypatch, cliente_api, pdf_factura):
    monkeypatch.setenv("DS_UMBRAL_AUTO_APROBACION", "1.01")  # inalcanzable
    get_settings.cache_clear()
    creada = _subir(cliente_api, pdf_factura)
    assert creada["estado"] == "needs_review"
    listado = cliente_api.get("/invoices", params={"estado": "needs_review"}).json()
    assert any(item["id"] == creada["id"] for item in listado["items"])


def test_listado_con_filtro_por_estado(cliente_api, pdf_factura):
    creada = _subir(cliente_api, pdf_factura)
    aprobadas = cliente_api.get("/invoices", params={"estado": "auto_approved"}).json()
    assert aprobadas["total"] >= 1
    assert any(item["id"] == creada["id"] for item in aprobadas["items"])
    vacias = cliente_api.get("/invoices", params={"estado": "failed"}).json()
    assert all(item["id"] != creada["id"] for item in vacias["items"])
    assert cliente_api.get("/invoices", params={"estado": "inexistente"}).status_code == 422


def test_fichero_original_recuperable(cliente_api, pdf_factura):
    creada = _subir(cliente_api, pdf_factura)
    respuesta = cliente_api.get(f"/invoices/{creada['id']}/file")
    assert respuesta.status_code == 200
    assert respuesta.content[:5] == b"%PDF-"


def test_revision_con_correcciones_guarda_diff(cliente_api, pdf_factura, factura_valida):
    creada = _subir(cliente_api, pdf_factura)
    corregida = factura_valida.model_dump(mode="json")
    corregida["numero_factura"] = "F-CORREGIDA-1"
    corregida["total"] = str(Decimal(str(corregida["total"])) + Decimal("0.01"))

    respuesta = cliente_api.post(
        f"/invoices/{creada['id']}/review", json={"factura": corregida}
    )
    assert respuesta.status_code == 200, respuesta.text
    datos = respuesta.json()
    assert datos["estado"] == "corrected"
    assert datos["correcciones"] == 2

    detalle = cliente_api.get(f"/invoices/{creada['id']}").json()
    assert detalle["estado"] == "corrected"
    assert detalle["extraccion"]["origen"] == "revision_humana"
    assert detalle["extraccion"]["factura"]["numero_factura"] == "F-CORREGIDA-1"


def test_aprobacion_sin_cambios(cliente_api, pdf_factura):
    creada = _subir(cliente_api, pdf_factura)
    respuesta = cliente_api.post(f"/invoices/{creada['id']}/review", json={"aprobar": True})
    assert respuesta.status_code == 200
    assert respuesta.json()["estado"] == "approved"
    assert respuesta.json()["correcciones"] == 0


def test_tipo_no_soportado_da_415(cliente_api):
    respuesta = cliente_api.post(
        "/invoices", files={"file": ("notas.txt", b"hola", "text/plain")}
    )
    assert respuesta.status_code == 415


def test_revision_sin_extraccion_da_409(cliente_api, monkeypatch, pdf_factura):
    # Forzamos fallo del extractor para que no haya extracción que revisar.
    class ClienteRoto:
        def __init__(self, *args, **kwargs):
            pass

        def extraer(self, imagenes_b64):
            raise RuntimeError("VLM caído")

    monkeypatch.setattr("docustruct.intake.jobs.ClienteVLM", ClienteRoto)
    creada = _subir(cliente_api, pdf_factura)
    assert creada["estado"] == "failed"
    respuesta = cliente_api.post(f"/invoices/{creada['id']}/review", json={"aprobar": True})
    assert respuesta.status_code == 409


def test_subida_normaliza_nombre(cliente_api, pdf_factura):
    respuesta = cliente_api.post(
        "/invoices", files={"file": ("../../escape.pdf", pdf_factura, "application/pdf")}
    )
    assert respuesta.status_code == 201, respuesta.text
    assert respuesta.json()["filename"] == "escape.pdf"
    invoice_id = respuesta.json()["id"]
    original = cliente_api.get(f"/invoices/{invoice_id}/file")
    assert original.content == pdf_factura


@pytest.mark.parametrize("filename", [".", ".."])
def test_subida_rechaza_nombre_invalido(cliente_api, filename):
    respuesta = cliente_api.post(
        "/invoices", files={"file": (filename, b"invalid", "application/pdf")}
    )
    assert respuesta.status_code == 400
