"""La UI de revisión se autentica ante la API con DS_API_TOKEN (httpx mockeado con respx)."""

import pytest
import respx

from docustruct.config import get_settings
from docustruct.review.app import aprobar, listar_pendientes

API = "http://api.test"


@pytest.fixture
def api_falsa(monkeypatch):
    monkeypatch.setenv("DS_API_URL", API)
    get_settings.cache_clear()
    with respx.mock(base_url=API, assert_all_called=False) as mock:
        mock.get("/invoices").respond(json={"total": 0, "items": []})
        mock.post("/invoices/abc/review").respond(json={"estado": "approved", "correcciones": 0})
        yield mock


def test_envia_el_token_bearer(api_falsa, token_api):
    assert listar_pendientes() == []
    assert aprobar("abc").startswith("OK")
    cabeceras = [llamada.request.headers.get("Authorization") for llamada in api_falsa.calls]
    assert cabeceras == [f"Bearer {token_api}"] * 2


def test_sin_token_no_envia_cabecera(api_falsa, monkeypatch):
    monkeypatch.setenv("DS_API_TOKEN", "")
    get_settings.cache_clear()
    assert listar_pendientes() == []
    assert "Authorization" not in api_falsa.calls.last.request.headers
