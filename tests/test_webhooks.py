"""El webhook y los fallos del VLM no dejan URLs con secretos en el log ni en la API.

La URL de un webhook de Slack, Teams o Discord lleva el token en la ruta, y el
mensaje de un ``httpx.HTTPStatusError`` repite la URL completa, credenciales
incluidas.
"""

import logging

import httpx
import pytest
import respx

from docustruct.config import get_settings
from docustruct.db import base as db_base
from docustruct.db import models
from docustruct.intake import jobs, storage, webhooks

URL_SECRETA = "https://usuario:clave-secreta@hooks.example.com/services/T000/B000/TOKENSECRETO"


@pytest.fixture
def webhook_secreto(monkeypatch):
    monkeypatch.setenv("DS_WEBHOOK_URL", URL_SECRETA)
    get_settings.cache_clear()


def _sin_secretos(texto: str) -> bool:
    return not any(s in texto for s in ("TOKENSECRETO", "clave-secreta", "usuario", "/services"))


@pytest.mark.parametrize(
    "respuesta",
    [httpx.Response(404, text="no_service"), httpx.ConnectError("[Errno 111] Connection refused")],
    ids=["http-404", "sin-conexion"],
)
def test_un_webhook_fallido_no_registra_su_url(webhook_secreto, caplog, respuesta):
    with respx.mock() as mock, caplog.at_level(logging.WARNING, logger=webhooks.__name__):
        ruta = mock.post(URL_SECRETA)
        if isinstance(respuesta, Exception):
            ruta.mock(side_effect=respuesta)
        else:
            ruta.mock(return_value=respuesta)
        assert webhooks.notificar_webhook({"invoice_id": "x"}) is False
    mensajes = " ".join(registro.getMessage() for registro in caplog.records)
    assert "https://hooks.example.com" in mensajes
    assert "HTTP 404" in mensajes or "ConnectError" in mensajes
    assert _sin_secretos(mensajes)


def test_destino_para_log():
    assert webhooks.destino_para_log(URL_SECRETA) == "https://hooks.example.com"
    assert webhooks.destino_para_log("http://10.0.0.5:8080/hook?token=abc") == "http://10.0.0.5:8080"
    assert webhooks.destino_para_log("http://host:puerto/x") == "<URL no válida>"


def test_un_fallo_http_del_vlm_no_guarda_su_url(monkeypatch, webhook_secreto):
    """El motivo guardado lo devuelven GET /invoices/{id} y el webhook de fallo."""
    url_vlm = "http://admin:clave-vlm@vlm.interno:8000/v1/chat/completions"
    enviados: list[dict] = []

    class ClienteVLMCaido:
        def extraer(self, imagenes_b64):
            peticion = httpx.Request("POST", url_vlm)
            respuesta = httpx.Response(500, request=peticion)
            respuesta.raise_for_status()

    monkeypatch.setattr(jobs, "ClienteVLM", ClienteVLMCaido)
    monkeypatch.setattr(jobs, "documento_a_imagenes", lambda datos, nombre: [])
    monkeypatch.setattr(jobs, "notificar_webhook", enviados.append)

    db_base.init_db()
    with db_base.crear_sesion() as sesion:
        factura_db = models.Invoice(filename="f.pdf", content_type="application/pdf")
        sesion.add(factura_db)
        sesion.commit()
        factura_db.storage_key = storage.guardar_original(factura_db.id, "f.pdf", b"%PDF-")
        sesion.commit()
        invoice_id = factura_db.id

    assert jobs.procesar_factura(invoice_id) == models.FAILED
    with db_base.crear_sesion() as sesion:
        error = sesion.get(models.Invoice, invoice_id).error
    assert error == "Backend VLM no disponible (HTTP 500)"
    assert enviados[-1]["error"] == error
    assert "clave-vlm" not in error and "vlm.interno" not in error
