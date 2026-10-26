"""Tests del evaluador F1 por campo con casos controlados."""

import copy
import json

import pytest

from docustruct.training import eval_field_f1 as evaluador


def _escribir(directorio, nombre, datos):
    directorio.mkdir(parents=True, exist_ok=True)
    (directorio / nombre).write_text(
        json.dumps(datos, ensure_ascii=False), encoding="utf-8"
    )


@pytest.fixture
def par_directorios(tmp_path, factura_valida):
    gold = tmp_path / "gold"
    pred = tmp_path / "pred"
    datos = factura_valida.model_dump(mode="json")
    _escribir(gold, "factura_0001.json", datos)
    return gold, pred, datos


def test_prediccion_igual_a_gold_da_f1_1(par_directorios):
    gold, pred, datos = par_directorios
    _escribir(pred, "factura_0001.json", copy.deepcopy(datos))
    resultado = evaluador.evaluar_directorios(gold, pred)
    assert resultado.micro.f1 == 1.0
    assert resultado.macro_f1 == 1.0
    assert resultado.por_campo["lineas"].fp == 0
    assert resultado.predicciones_faltantes == []


def test_total_incorrecto_penaliza_solo_ese_campo(par_directorios):
    gold, pred, datos = par_directorios
    erronea = copy.deepcopy(datos)
    erronea["total"] = "9999.99"
    _escribir(pred, "factura_0001.json", erronea)
    resultado = evaluador.evaluar_directorios(gold, pred)
    assert resultado.por_campo["total"].f1 == 0.0
    assert resultado.por_campo["numero_factura"].f1 == 1.0
    assert resultado.micro.f1 < 1.0


def test_linea_ausente_cuenta_como_fn(par_directorios):
    gold, pred, datos = par_directorios
    erronea = copy.deepcopy(datos)
    erronea["lineas"] = erronea["lineas"][:-1]
    _escribir(pred, "factura_0001.json", erronea)
    resultado = evaluador.evaluar_directorios(gold, pred)
    assert resultado.por_campo["lineas"].fn == 1
    assert resultado.por_campo["lineas"].tp == len(datos["lineas"]) - 1


def test_normalizaciones_no_penalizan(par_directorios):
    gold, pred, datos = par_directorios
    equivalente = copy.deepcopy(datos)
    equivalente["numero_factura"] = f"  {datos['numero_factura'].lower()}  "
    equivalente["emisor"]["nif"] = f"{datos['emisor']['nif'][:1]}-{datos['emisor']['nif'][1:]}"
    equivalente["total"] = float(datos["total"])  # número en vez de cadena
    if datos["fecha_emision"]:
        anio, mes, dia = datos["fecha_emision"].split("-")
        equivalente["fecha_emision"] = f"{int(dia):02d}/{int(mes):02d}/{anio}"
    _escribir(pred, "factura_0001.json", equivalente)
    resultado = evaluador.evaluar_directorios(gold, pred)
    assert resultado.por_campo["numero_factura"].f1 == 1.0
    assert resultado.por_campo["emisor.nif"].f1 == 1.0
    assert resultado.por_campo["total"].f1 == 1.0
    assert resultado.por_campo["fecha_emision"].f1 == 1.0


def test_prediccion_faltante_cuenta_fn_y_se_reporta(par_directorios):
    gold, pred, _ = par_directorios
    pred.mkdir(parents=True, exist_ok=True)  # directorio vacío
    resultado = evaluador.evaluar_directorios(gold, pred)
    assert resultado.predicciones_faltantes == ["factura_0001.json"]
    assert resultado.micro.f1 == 0.0
    assert resultado.micro.fn > 0 and resultado.micro.fp == 0


def test_tabla_markdown_incluye_micro_y_macro(par_directorios):
    gold, pred, datos = par_directorios
    _escribir(pred, "factura_0001.json", datos)
    resultado = evaluador.evaluar_directorios(gold, pred)
    tabla = evaluador.tabla_markdown(resultado)
    assert "| Campo |" in tabla and "**micro**" in tabla and "macro-F1" in tabla


def test_fecha_imposible_en_la_prediccion_cuenta_como_error():
    """Una fecha como 31/02 en la predicción es FP+FN, no una excepción que tumbe el gate."""
    conteos: dict = {}
    evaluador.evaluar_par(
        {"fecha_emision": "2026-02-28"}, {"fecha_emision": "31/02/2026"}, conteos
    )
    assert (conteos["fecha_emision"].fp, conteos["fecha_emision"].fn) == (1, 1)
