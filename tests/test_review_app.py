"""La UI de revisión se autentica ante la API con DS_API_TOKEN (httpx mockeado con respx)."""

import pytest
import respx

from docustruct.config import get_settings
from docustruct.review.app import (
    aprobar,
    exportar_csv_contable,
    listar_pendientes,
    resumen_libro_contable,
)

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


def test_main_salta_al_entorno_con_gradio(monkeypatch, tmp_path):
    """En la imagen, gradio vive en /opt/venv-ui: sin él, main() se relanza allí."""
    from docustruct.review import app as review_app

    python_ui = tmp_path / "python"
    python_ui.touch()
    monkeypatch.setattr(review_app, "PYTHON_UI", python_ui)
    monkeypatch.setattr(review_app.importlib.util, "find_spec", lambda nombre: None)
    llamadas = []

    class Relanzado(Exception):
        pass

    def execv_falso(*args):  # el execv real no vuelve
        llamadas.append(args)
        raise Relanzado

    monkeypatch.setattr(review_app.os, "execv", execv_falso)
    monkeypatch.setattr(review_app, "construir_demo", lambda: pytest.fail("sin relanzar"))
    with pytest.raises(Relanzado):
        review_app.main()
    assert llamadas == [(python_ui, [str(python_ui), "-m", "docustruct.review.app"])]
    # Ya dentro del entorno de la UI no se vuelve a relanzar
    monkeypatch.setattr(review_app.sys, "executable", str(python_ui))
    assert review_app._python_con_gradio() is None


def test_resumen_y_csv_libro_contable(api_falsa, token_api):
    api_falsa.get("/exports/accounting").mock(
        side_effect=[
            respx.MockResponse(
                200,
                json={
                    "total": 1,
                    "total_disponible": 1,
                    "has_more": False,
                    "totales_por_moneda": {
                        "EUR": {
                            "base_imponible": "100.00",
                            "cuota_iva": "21.00",
                            "total": "121.00",
                        }
                    },
                    "items": [
                        {
                            "invoice_id": "inv-1",
                            "numero_factura": "F-2026-01",
                            "fecha_emision": "2026-08-01",
                            "emisor_nif": "B12345678",
                            "base_imponible": "100.00",
                            "cuota_iva": "21.00",
                            "total": "121.00",
                            "moneda": "EUR",
                            "estado": "approved",
                        }
                    ],
                },
            ),
            respx.MockResponse(
                200,
                text="invoice_id,numero_factura,total\r\ninv-1,F-2026-01,121.00\r\n",
                headers={"X-Has-More": "false", "X-Total-Disponible": "1"},
            ),
        ]
    )

    resumen_md, filas = resumen_libro_contable("eur")
    assert "EUR" in resumen_md
    assert "121.00" in resumen_md
    assert "Aviso" not in resumen_md
    assert filas[0][1] == "F-2026-01"
    assert api_falsa.calls.last.request.url.params["moneda"] == "EUR"
    assert api_falsa.calls.last.request.url.params["offset"] == "0"
    assert api_falsa.calls.last.request.headers.get("Authorization") == f"Bearer {token_api}"

    csv_txt = exportar_csv_contable("eur")
    assert "F-2026-01,121.00" in csv_txt
    assert api_falsa.calls.last.request.url.params["formato"] == "csv"
    assert api_falsa.calls.last.request.url.params["limit"] == "500"
    assert len(api_falsa.calls) == 2  # sin has_more no se pide una segunda página


def _pagina_json(items, *, has_more, totales_por_moneda, total_disponible=3):
    return respx.MockResponse(
        200,
        json={
            "total": len(items),
            "total_disponible": total_disponible,
            "has_more": has_more,
            "totales_por_moneda": totales_por_moneda,
            "items": items,
        },
    )


def test_libro_contable_encadena_paginas(api_falsa):
    """La API pagina de 500 en 500: la UI sigue ``has_more`` y suma los totales por moneda."""
    api_falsa.get("/exports/accounting").mock(
        side_effect=[
            _pagina_json(
                [
                    {"invoice_id": "inv-1", "numero_factura": "F-1", "moneda": "EUR"},
                    {"invoice_id": "inv-2", "numero_factura": "F-2", "moneda": "USD"},
                ],
                has_more=True,
                totales_por_moneda={
                    "EUR": {"base_imponible": "100.00", "cuota_iva": "21.00", "total": "121.00"},
                    "USD": {"base_imponible": "10.00", "cuota_iva": "0.00", "total": "10.00"},
                },
            ),
            _pagina_json(
                [{"invoice_id": "inv-3", "numero_factura": "F-3", "moneda": "EUR"}],
                has_more=False,
                totales_por_moneda={
                    "EUR": {"base_imponible": "50.00", "cuota_iva": "10.50", "total": "60.50"}
                },
            ),
        ]
    )

    resumen_md, filas = resumen_libro_contable("")
    assert [fila[0] for fila in filas] == ["inv-1", "inv-2", "inv-3"]
    assert "**3**" in resumen_md
    assert "181.50" in resumen_md  # EUR sumado entre páginas
    assert "10.00" in resumen_md
    assert "Aviso" not in resumen_md
    peticiones = [llamada.request.url.params for llamada in api_falsa.calls]
    assert [p["offset"] for p in peticiones] == ["0", "500"]
    assert all(p["limit"] == "500" for p in peticiones)
    assert all("moneda" not in p for p in peticiones)


def test_csv_contable_encadena_paginas_sin_repetir_cabecera(api_falsa):
    api_falsa.get("/exports/accounting").mock(
        side_effect=[
            respx.MockResponse(
                200,
                text="invoice_id,total\r\ninv-1,121.00\r\n",
                headers={"X-Has-More": "true", "X-Total-Disponible": "2"},
            ),
            respx.MockResponse(
                200,
                text="invoice_id,total\r\ninv-2,60.50\r\n",
                headers={"X-Has-More": "false", "X-Total-Disponible": "2"},
            ),
        ]
    )
    assert exportar_csv_contable("eur") == "invoice_id,total\r\ninv-1,121.00\r\ninv-2,60.50\r\n"
    peticiones = [llamada.request.url.params for llamada in api_falsa.calls]
    assert [p["offset"] for p in peticiones] == ["0", "500"]
    assert all(p["formato"] == "csv" and p["moneda"] == "EUR" for p in peticiones)


def test_libro_contable_avisa_si_supera_el_tope_de_paginas(api_falsa, monkeypatch):
    from docustruct.review import app as review_app

    monkeypatch.setattr(review_app, "_MAX_PAGINAS_LIBRO", 2)
    api_falsa.get("/exports/accounting").mock(
        return_value=_pagina_json(
            [{"invoice_id": "inv-x", "moneda": "EUR"}],
            has_more=True,
            total_disponible=5000,
            totales_por_moneda={
                "EUR": {"base_imponible": "1.00", "cuota_iva": "0.21", "total": "1.21"}
            },
        )
    )
    resumen_md, filas = resumen_libro_contable("")
    assert len(filas) == 2
    assert len(api_falsa.calls) == 2  # se para en el tope aunque has_more siga activo
    assert "Aviso" in resumen_md
    assert "5000" in resumen_md
    assert "1000" in resumen_md  # 2 páginas x 500
