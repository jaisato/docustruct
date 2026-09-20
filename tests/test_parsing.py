"""Tests del parser robusto de respuestas del VLM."""

import json

import pytest
from pydantic import ValidationError

from docustruct.extract.parsing import ErrorParseo, extraer_bloque_json, parsear_factura


def _json_factura(factura_valida) -> str:
    return json.dumps(factura_valida.model_dump(mode="json"), ensure_ascii=False)


def test_json_limpio(factura_valida):
    factura = parsear_factura(_json_factura(factura_valida))
    assert factura.numero_factura == factura_valida.numero_factura
    assert factura.total == factura_valida.total


def test_json_en_bloque_markdown(factura_valida):
    texto = f"Aquí tienes el resultado:\n```json\n{_json_factura(factura_valida)}\n```\nSaludos."
    factura = parsear_factura(texto)
    assert factura.emisor.nif == factura_valida.emisor.nif


def test_json_rodeado_de_prosa(factura_valida):
    texto = (
        "He analizado la factura con atención. "
        f"El resultado es {_json_factura(factura_valida)} y nada más que añadir."
    )
    factura = parsear_factura(texto)
    assert len(factura.lineas) == len(factura_valida.lineas)


def test_llaves_dentro_de_cadenas():
    datos = extraer_bloque_json('bla {"a": "texto con { y } dentro", "b": 2} bla')
    assert datos == {"a": "texto con { y } dentro", "b": 2}


def test_sin_json_lanza_error_parseo():
    with pytest.raises(ErrorParseo):
        extraer_bloque_json("No hay nada estructurado aquí.")
    with pytest.raises(ErrorParseo):
        extraer_bloque_json("")


def test_json_que_no_cumple_esquema_lanza_validation_error():
    with pytest.raises(ValidationError):
        parsear_factura('{"numero_factura": "F-1"}')  # faltan emisor, receptor, total


def test_fechas_espanolas_se_normalizan(factura_valida):
    datos = factura_valida.model_dump(mode="json")
    datos["fecha_emision"] = "31/01/2026"
    factura = parsear_factura(json.dumps(datos, ensure_ascii=False))
    assert factura.fecha_emision.isoformat() == "2026-01-31"
