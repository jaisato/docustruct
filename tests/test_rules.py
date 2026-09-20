"""Tests del orquestador de reglas y su score determinista."""

from decimal import Decimal

from docustruct.validate import rules


def test_factura_sintetica_valida_da_score_1(factura_valida):
    informe = rules.evaluar(factura_valida)
    assert informe.ok
    assert informe.errores == []
    assert informe.score == 1.0


def test_nif_emisor_invalido_es_error(factura_valida):
    factura_valida.emisor.nif = "B12345678"  # el control correcto de 1234567 es 4
    informe = rules.evaluar(factura_valida)
    codigos = {error.codigo for error in informe.errores}
    assert "E_NIF_EMISOR_INVALIDO" in codigos
    assert not informe.ok
    assert informe.score < 1.0
    assert informe.severidad_de("emisor.nif") == "error"


def test_receptor_sin_nif_es_warning(factura_valida):
    factura_valida.receptor.nif = None
    informe = rules.evaluar(factura_valida)
    assert informe.ok  # warning no bloquea
    assert {aviso.codigo for aviso in informe.warnings} >= {"W_RECEPTOR_SIN_NIF"}
    assert informe.severidad_de("receptor.nif") == "warning"


def test_vencimiento_anterior_a_emision_es_warning(factura_valida):
    factura_valida.fecha_vencimiento = factura_valida.fecha_emision.replace(
        year=factura_valida.fecha_emision.year - 1
    )
    informe = rules.evaluar(factura_valida)
    assert "W_VENCIMIENTO_ANTERIOR" in {aviso.codigo for aviso in informe.warnings}


def test_score_baja_con_errores(factura_valida):
    factura_valida.total = factura_valida.total + Decimal("100")
    factura_valida.numero_factura = " "
    informe = rules.evaluar(factura_valida)
    assert len(informe.errores) >= 2
    assert informe.score <= 1.0 - 0.15 * len(informe.errores) + 1e-9
