"""Tests de la API con TestClient y extractor VLM mockeado (sin red ni GPU)."""

import copy
import csv
import io
import logging
from decimal import Decimal

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from PIL import Image

from docustruct.api.app import _detectar_tipo, create_app
from docustruct.config import get_settings
from docustruct.db import base as db_base
from docustruct.db import models
from docustruct.extract.vlm import ResultadoVLM
from docustruct.synth.render import factura_a_pdf


@pytest.fixture
def pdf_factura(tmp_path, factura_valida) -> bytes:
    return factura_a_pdf(factura_valida, tmp_path / "subida.pdf").read_bytes()


@pytest.fixture
def png_factura() -> bytes:
    contenedor = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(contenedor, format="PNG")
    return contenedor.getvalue()


@pytest.fixture
def cliente_api(monkeypatch, factura_valida, token_api):
    """TestClient autenticado con el extractor VLM sustituido por un doble determinista."""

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
    with TestClient(create_app(), headers={"Authorization": f"Bearer {token_api}"}) as cliente:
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


@pytest.mark.parametrize(
    "params", [{"limit": 0}, {"limit": -1}, {"limit": 100000}, {"offset": -5}]
)
def test_listado_rechaza_paginacion_fuera_de_rango(cliente_api, params):
    assert cliente_api.get("/invoices", params=params).status_code == 422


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


@pytest.mark.parametrize(
    ("cabecera", "tipo"),
    [
        (b"%PDF-1.7\n", "application/pdf"),
        (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", "image/png"),
        (b"\xff\xd8\xff\xe0\x00\x10JFIF", "image/jpeg"),
        (b"II*\x00\x08\x00\x00\x00", "image/tiff"),
        (b"MM\x00*\x00\x00\x00\x08", "image/tiff"),
        (b"RIFF\x24\x00\x00\x00WEBPVP8 ", "image/webp"),
        (b"<html><script>alert(1)</script></html>", None),
        (b"RIFF\x24\x00\x00\x00WAVEfmt ", None),
        (b"GIF89a\x01\x00", None),
    ],
)
def test_detecta_tipo_por_firma(cabecera, tipo):
    assert _detectar_tipo(cabecera) == tipo


def test_mime_declarado_falso_da_415(cliente_api):
    # HTML con MIME y extensión de PDF: decide el contenido, no el cliente.
    html = b"<html><script>alert(1)</script></html>"
    respuesta = cliente_api.post(
        "/invoices", files={"file": ("factura.pdf", html, "application/pdf")}
    )
    assert respuesta.status_code == 415
    assert cliente_api.get("/invoices").json()["total"] == 0


def _multipart(contenido: bytes) -> bytes:
    """Cuerpo multipart (boundary ``xx``) con ``contenido`` como parte ``file``."""
    return (
        b'--xx\r\nContent-Disposition: form-data; name="file"; filename="factura.pdf"\r\n'
        b"Content-Type: application/pdf\r\n\r\n" + contenido + b"\r\n--xx--\r\n"
    )


def _subir_chunked(cliente_api, cuerpo: bytes):
    # Con un iterador, httpx manda Transfer-Encoding: chunked y no Content-Length.
    return cliente_api.post(
        "/invoices",
        content=iter([cuerpo]),
        headers={"Content-Type": "multipart/form-data; boundary=xx"},
    )


def test_subida_chunked_sin_content_length(cliente_api, pdf_factura):
    respuesta = _subir_chunked(cliente_api, _multipart(pdf_factura))
    assert respuesta.status_code == 201, respuesta.text
    assert cliente_api.get("/invoices").json()["total"] == 1


def test_subida_chunked_excesiva_da_413(monkeypatch, cliente_api):
    monkeypatch.setenv("DS_MAX_UPLOAD_MB", "1")
    get_settings.cache_clear()
    respuesta = _subir_chunked(cliente_api, _multipart(b"%PDF-" + b"0" * (3 * 1024 * 1024)))
    assert respuesta.status_code == 413
    # El corte del middleware (lo recibido supera el límite), no el de subir_factura.
    assert respuesta.json()["detail"] == "La petición supera el máximo de 1 MB"
    assert respuesta.headers["connection"] == "close"
    assert cliente_api.get("/invoices").json()["total"] == 0


def test_subida_demasiado_grande_da_413(monkeypatch, cliente_api):
    # Supera el límite por poco: pasa los del middleware (que dejan margen para la
    # envoltura multipart) y la corta la comprobación exacta de subir_factura.
    monkeypatch.setenv("DS_MAX_UPLOAD_MB", "1")
    get_settings.cache_clear()
    grande = b"%PDF-" + b"0" * (1024 * 1024)
    respuesta = cliente_api.post(
        "/invoices", files={"file": ("grande.pdf", grande, "application/pdf")}
    )
    assert respuesta.status_code == 413
    assert respuesta.json()["detail"] == "El fichero supera el máximo de 1 MB"
    assert cliente_api.get("/invoices").json()["total"] == 0


@pytest.mark.parametrize(
    ("documento", "nombre", "tipo_real"),
    [
        ("pdf_factura", "factura.pdf", "application/pdf"),
        ("png_factura", "factura.png", "image/png"),
    ],
)
def test_guarda_el_tipo_detectado_y_no_el_declarado(
    request, cliente_api, documento, nombre, tipo_real
):
    datos = request.getfixturevalue(documento)
    respuesta = cliente_api.post("/invoices", files={"file": (nombre, datos, "text/html")})
    assert respuesta.status_code == 201, respuesta.text
    invoice_id = respuesta.json()["id"]
    with db_base.crear_sesion() as sesion:
        assert sesion.get(models.Invoice, invoice_id).content_type == tipo_real
    original = cliente_api.get(f"/invoices/{invoice_id}/file")
    assert original.headers["content-type"] == tipo_real
    assert original.content == datos


@pytest.mark.parametrize(
    ("nombre", "disposicion"),
    [
        ("factura.pdf", 'attachment; filename="factura.pdf"'),
        ("factura española.pdf", "attachment; filename*=utf-8''factura%20espa%C3%B1ola.pdf"),
    ],
)
def test_original_se_descarga_como_adjunto_sin_sniffing(
    cliente_api, pdf_factura, nombre, disposicion
):
    respuesta = cliente_api.post(
        "/invoices", files={"file": (nombre, pdf_factura, "application/pdf")}
    )
    assert respuesta.status_code == 201, respuesta.text
    original = cliente_api.get(f"/invoices/{respuesta.json()['id']}/file")
    assert original.headers["content-disposition"] == disposicion
    assert original.headers["x-content-type-options"] == "nosniff"


def test_fila_antigua_con_mime_del_cliente_se_sirve_como_binario(cliente_api, pdf_factura):
    creada = _subir(cliente_api, pdf_factura)
    with db_base.crear_sesion() as sesion:  # fila guardada antes de detectar el tipo
        sesion.get(models.Invoice, creada["id"]).content_type = "text/html"
        sesion.commit()
    original = cliente_api.get(f"/invoices/{creada['id']}/file")
    assert original.headers["content-type"] == "application/octet-stream"
    assert original.headers["content-disposition"].startswith("attachment")
    assert original.headers["x-content-type-options"] == "nosniff"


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


def test_subida_con_nombre_largo_se_guarda_acortado(cliente_api, pdf_factura):
    """Un nombre de más de 255 bytes no cabe en el disco: la subida respondía 503,
    «Almacén de originales no disponible», con el almacén funcionando."""
    nombre = "ñ" * 200 + ".pdf"
    respuesta = cliente_api.post(
        "/invoices", files={"file": (nombre, pdf_factura, "application/pdf")}
    )
    assert respuesta.status_code == 201, respuesta.text
    guardado = respuesta.json()["filename"]
    assert guardado.endswith(".pdf") and len(guardado.encode("utf-8")) <= 255
    original = cliente_api.get(f"/invoices/{respuesta.json()['id']}/file")
    assert original.content == pdf_factura


@pytest.mark.parametrize("filename", [".", ".."])
def test_subida_rechaza_nombre_invalido(cliente_api, filename):
    respuesta = cliente_api.post(
        "/invoices", files={"file": (filename, b"invalid", "application/pdf")}
    )
    assert respuesta.status_code == 400


def _rutas_protegidas() -> list[tuple[str, str]]:
    return sorted(
        (metodo, ruta.path.replace("{invoice_id}", "x"))
        for ruta in create_app().routes
        if isinstance(ruta, APIRoute) and ruta.path != "/health"
        for metodo in ruta.methods
    )


@pytest.mark.parametrize(("metodo", "ruta"), _rutas_protegidas())
def test_todo_salvo_health_exige_token(metodo, ruta):
    with TestClient(create_app()) as cliente:
        respuesta = cliente.request(metodo, ruta)
    assert respuesta.status_code == 401
    assert respuesta.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "cabecera",
    [
        "Bearer token-incorrecto",
        "Bearer {token}x",
        "Bearer",
        "Basic dXN1YXJpbzpjbGF2ZQ==",
        "{token}",
    ],
)
def test_token_incorrecto_da_401(cabecera, token_api):
    # "{token}" se sustituye por el token válido: con sufijo o sin esquema no vale.
    cabeceras = {"Authorization": cabecera.format(token=token_api)}
    with TestClient(create_app(), headers=cabeceras) as cliente:
        assert cliente.get("/invoices").status_code == 401


def test_token_correcto_da_acceso(token_api):
    with TestClient(create_app(), headers={"Authorization": f"Bearer {token_api}"}) as cliente:
        assert cliente.get("/invoices").status_code == 200


def test_health_no_exige_token():
    with TestClient(create_app()) as cliente:
        assert cliente.get("/health").status_code == 200


def test_produccion_sin_token_no_arranca(monkeypatch):
    monkeypatch.setenv("DS_ENVIRONMENT", "production")
    monkeypatch.setenv("DS_API_TOKEN", "")
    get_settings.cache_clear()
    with pytest.raises(RuntimeError, match="DS_API_TOKEN"), TestClient(create_app()):
        pass


def test_produccion_con_token_exige_token(monkeypatch, token_api):
    monkeypatch.setenv("DS_ENVIRONMENT", "production")
    get_settings.cache_clear()
    with TestClient(create_app()) as cliente:
        assert cliente.get("/invoices").status_code == 401
        autorizado = {"Authorization": f"Bearer {token_api}"}
        assert cliente.get("/invoices", headers=autorizado).status_code == 200


def test_desarrollo_sin_token_avisa_y_deja_pasar(monkeypatch, caplog):
    monkeypatch.setenv("DS_API_TOKEN", "")
    get_settings.cache_clear()
    with (
        caplog.at_level(logging.WARNING, logger="docustruct.api.app"),
        TestClient(create_app()) as cliente,
    ):
        assert cliente.get("/invoices").status_code == 200
    assert "SIN autenticación" in caplog.text


def test_exportar_libro_contable_json_y_csv(cliente_api, pdf_factura, factura_valida):
    creada = _subir(cliente_api, pdf_factura)
    corregida = factura_valida.model_dump(mode="json")
    corregida["emisor"]["nombre"] = "=SUM(A1:A2)"
    cliente_api.post(f"/invoices/{creada['id']}/review", json={"factura": corregida})

    res_json = cliente_api.get("/exports/accounting")
    assert res_json.status_code == 200
    cuerpo = res_json.json()
    assert cuerpo["total"] == 1
    fila = cuerpo["items"][0]
    assert fila["invoice_id"] == creada["id"]
    assert fila["estado"] == "corrected"
    assert fila["origen_extraccion"] == "revision_humana"
    assert Decimal(fila["total"]) == factura_valida.total
    assert Decimal(cuerpo["totales"]["total"]) == factura_valida.total
    assert Decimal(cuerpo["totales_por_moneda"]["EUR"]["total"]) == factura_valida.total

    res_csv = cliente_api.get("/exports/accounting", params={"formato": "csv"})
    assert res_csv.status_code == 200
    assert res_csv.headers["content-type"].startswith("text/csv")
    assert res_csv.headers["x-content-type-options"] == "nosniff"
    texto_csv = res_csv.text
    assert "invoice_id,estado,origen_extraccion" in texto_csv
    # Escapado contra CSV formula injection
    assert "'=SUM(A1:A2)" in texto_csv

    invalido = cliente_api.get("/exports/accounting", params={"estado": "inexistente"})
    assert invalido.status_code == 422


def test_exportar_csv_conserva_importes_negativos(cliente_api, pdf_factura, factura_valida):
    """Una rectificativa (importes negativos) sigue siendo numérica en el CSV."""
    creada = _subir(cliente_api, pdf_factura)
    corregida = factura_valida.model_dump(mode="json")
    for desglose in corregida["desglose_iva"]:
        desglose["base"] = str(-Decimal(str(desglose["base"])))
        desglose["cuota"] = str(-Decimal(str(desglose["cuota"])))
    corregida["total"] = str(-Decimal(str(corregida["total"])))
    corregida["emisor"]["nombre"] = "  =HYPERLINK(\"http://x\")"
    corregida["numero_factura"] = "-R-0001"
    cliente_api.post(f"/invoices/{creada['id']}/review", json={"factura": corregida})

    texto = cliente_api.get("/exports/accounting", params={"formato": "csv"}).text
    filas = list(csv.DictReader(io.StringIO(texto)))
    assert len(filas) == 1
    assert Decimal(filas[0]["total"]) == -factura_valida.total
    assert Decimal(filas[0]["base_imponible"]) < 0
    # Los campos de texto se siguen neutralizando, también con espacios delante.
    assert filas[0]["numero_factura"] == "'-R-0001"
    assert filas[0]["emisor_nombre"].startswith("'")


def test_exportar_pagina_tras_filtrar_por_moneda(cliente_api, pdf_factura, factura_valida):
    """``limit``/``offset`` cuentan filas del libro, no facturas antes del filtro."""
    ids = [_subir(cliente_api, pdf_factura)["id"] for _ in range(4)]
    en_usd = factura_valida.model_dump(mode="json")
    en_usd["moneda"] = "USD"
    # La más antigua pasa a USD: con el límite aplicado antes del filtro no salía.
    cliente_api.post(f"/invoices/{ids[0]}/review", json={"factura": en_usd})

    usd = cliente_api.get("/exports/accounting", params={"moneda": "usd", "limit": 1}).json()
    assert [f["invoice_id"] for f in usd["items"]] == [ids[0]]
    assert usd["total_disponible"] == 1
    assert usd["has_more"] is False

    eur = cliente_api.get(
        "/exports/accounting", params={"moneda": "EUR", "limit": 2, "offset": 1}
    ).json()
    assert [f["invoice_id"] for f in eur["items"]] == [ids[2], ids[1]]
    assert eur["total_disponible"] == 3  # la USD no cuenta para este filtro
    assert eur["has_more"] is False
    todas = cliente_api.get("/exports/accounting", params={"limit": 500}).json()
    assert todas["total"] == todas["total_disponible"] == 4
    assert todas["totales"] is None  # dos monedas: no hay un total único
    assert set(todas["totales_por_moneda"]) == {"EUR", "USD"}


def test_exportar_pagina_has_more_y_cabeceras_csv(cliente_api, pdf_factura):
    ids = [_subir(cliente_api, pdf_factura)["id"] for _ in range(3)]

    primera = cliente_api.get("/exports/accounting", params={"limit": 2}).json()
    assert [f["invoice_id"] for f in primera["items"]] == [ids[2], ids[1]]
    assert (primera["total"], primera["total_disponible"]) == (2, 3)
    assert (primera["offset"], primera["limit"], primera["has_more"]) == (0, 2, True)

    segunda = cliente_api.get("/exports/accounting", params={"limit": 2, "offset": 2}).json()
    assert [f["invoice_id"] for f in segunda["items"]] == [ids[0]]
    assert segunda["has_more"] is False

    vacia = cliente_api.get("/exports/accounting", params={"offset": 3}).json()
    assert vacia["items"] == []
    assert vacia["has_more"] is False
    assert vacia["total_disponible"] == 3
    assert vacia["totales"]["total"] == "0.00"

    # En CSV la paginación viaja en cabeceras; las filas de datos no llevan la de columnas.
    csv_1 = cliente_api.get("/exports/accounting", params={"formato": "csv", "limit": 2})
    assert csv_1.headers["x-has-more"] == "true"
    assert csv_1.headers["x-total-disponible"] == "3"
    assert len(list(csv.DictReader(io.StringIO(csv_1.text)))) == 2
    csv_2 = cliente_api.get(
        "/exports/accounting", params={"formato": "csv", "limit": 2, "offset": 2}
    )
    assert csv_2.headers["x-has-more"] == "false"
    assert len(list(csv.DictReader(io.StringIO(csv_2.text)))) == 1


@pytest.mark.parametrize("estado", ["received", "processing", "needs_review", "failed"])
def test_exportar_rechaza_estados_no_contables(cliente_api, estado):
    """El libro es de facturas verificadas: un estado previo o fallido no se exporta."""
    respuesta = cliente_api.get("/exports/accounting", params={"estado": estado})
    assert respuesta.status_code == 422
    assert "no contable" in respuesta.json()["detail"]


def test_exportar_filtra_por_estado_contable(cliente_api, pdf_factura):
    automatica = _subir(cliente_api, pdf_factura)  # auto_approved
    aprobada = _subir(cliente_api, pdf_factura)
    cliente_api.post(f"/invoices/{aprobada['id']}/review", json={"aprobar": True})

    def ids_con(estado):
        cuerpo = cliente_api.get("/exports/accounting", params={"estado": estado}).json()
        return [f["invoice_id"] for f in cuerpo["items"]]

    assert ids_con("approved") == [aprobada["id"]]
    assert ids_con("auto_approved") == [automatica["id"]]
    assert ids_con("corrected") == []


@pytest.mark.parametrize(
    "params",
    [{"limit": 0}, {"limit": 501}, {"offset": -1}, {"moneda": "EURO"}, {"moneda": "E1R"}],
)
def test_exportar_rechaza_parametros_fuera_de_rango(cliente_api, params):
    assert cliente_api.get("/exports/accounting", params=params).status_code == 422


def test_exportar_ignora_facturas_sin_extraccion(cliente_api, pdf_factura):
    creada = _subir(cliente_api, pdf_factura)
    with db_base.crear_sesion() as sesion:  # fila huérfana: estado contable sin extracción
        sesion.add(
            models.Invoice(
                filename="sin.pdf", content_type="application/pdf", status=models.APPROVED
            )
        )
        sesion.commit()
    cuerpo = cliente_api.get("/exports/accounting").json()
    assert [f["invoice_id"] for f in cuerpo["items"]] == [creada["id"]]
    assert cuerpo["total_disponible"] == 1


def test_original_borrado_del_disco_da_404(cliente_api, pdf_factura, tmp_path):
    creada = _subir(cliente_api, pdf_factura)
    for fichero in (tmp_path / "originales").rglob("*.pdf"):
        fichero.unlink()
    respuesta = cliente_api.get(f"/invoices/{creada['id']}/file")
    assert respuesta.status_code == 404
