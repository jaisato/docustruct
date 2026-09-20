"""Tests del cliente VLM con httpx mockeado (respx): reintentos y json_schema."""

import base64
import json

import httpx
import pytest
import respx

from docustruct.config import Ajustes
from docustruct.extract.vlm import ClienteVLM, ErrorExtraccion

BASE = "http://vlm.test/v1"
# PNG de 1x1 píxel (cabecera mínima) para no depender de PIL en estos tests.
IMAGEN_B64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()


def _ajustes(**cambios) -> Ajustes:
    valores = {
        "vlm_base_url": BASE,
        "vlm_api_key": "test",
        "vlm_model": "modelo-test",
        "vlm_max_reintentos": 2,
        "vlm_usar_json_schema": False,
    }
    valores.update(cambios)
    return Ajustes(**valores)


def _respuesta(contenido: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": contenido}}]})


@respx.mock
def test_extraccion_a_la_primera(factura_valida):
    ruta = respx.post(f"{BASE}/chat/completions").mock(
        return_value=_respuesta(json.dumps(factura_valida.model_dump(mode="json")))
    )
    resultado = ClienteVLM(_ajustes()).extraer([IMAGEN_B64])
    assert resultado.intentos == 1
    assert resultado.factura.total == factura_valida.total
    peticion = json.loads(ruta.calls[0].request.content)
    assert peticion["model"] == "modelo-test"
    assert "response_format" not in peticion
    contenido_usuario = peticion["messages"][1]["content"]
    assert contenido_usuario[0]["type"] == "image_url"
    assert contenido_usuario[0]["image_url"]["url"].startswith("data:image/png;base64,")


@respx.mock
def test_reintento_con_feedback_tras_respuesta_invalida(factura_valida):
    ruta = respx.post(f"{BASE}/chat/completions")
    ruta.side_effect = [
        _respuesta("Lo siento, no puedo devolver JSON."),
        _respuesta(json.dumps(factura_valida.model_dump(mode="json"))),
    ]
    resultado = ClienteVLM(_ajustes()).extraer([IMAGEN_B64])
    assert resultado.intentos == 2
    assert len(resultado.respuestas_crudas) == 2
    segunda_peticion = json.loads(ruta.calls[1].request.content)
    # system + user + assistant(fallida) + user(feedback)
    assert len(segunda_peticion["messages"]) == 4
    assert "no es válida" in segunda_peticion["messages"][3]["content"]


@respx.mock
def test_agota_reintentos_y_lanza_error():
    ruta = respx.post(f"{BASE}/chat/completions").mock(
        return_value=_respuesta("respuesta sin json")
    )
    with pytest.raises(ErrorExtraccion) as info:
        ClienteVLM(_ajustes()).extraer([IMAGEN_B64])
    assert ruta.call_count == 3  # 1 intento + 2 reintentos
    assert len(info.value.respuestas) == 3


@respx.mock
def test_flag_json_schema_incluye_response_format(factura_valida):
    ruta = respx.post(f"{BASE}/chat/completions").mock(
        return_value=_respuesta(json.dumps(factura_valida.model_dump(mode="json")))
    )
    ClienteVLM(_ajustes(vlm_usar_json_schema=True)).extraer([IMAGEN_B64])
    peticion = json.loads(ruta.calls[0].request.content)
    assert peticion["response_format"]["type"] == "json_schema"
    esquema = peticion["response_format"]["json_schema"]["schema"]
    assert esquema["properties"]["total"]["type"] == "number"  # Decimal simplificado
