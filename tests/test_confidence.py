"""Tests del score de confianza por campo y la decisión de auto-aprobación."""

import copy
from datetime import date
from decimal import Decimal

from docustruct.extract import confidence
from docustruct.validate import rules


def test_factura_perfecta_se_auto_aprueba(factura_valida):
    informe = rules.evaluar(factura_valida)
    resultado = confidence.puntuar(factura_valida, informe, umbral=0.85)
    assert resultado.decision == "auto_approve"
    assert resultado.global_score == 1.0
    assert all(campo.score == 1.0 for campo in resultado.por_campo.values())


def test_acuerdo_entre_pasadas_sube_la_confianza(factura_valida):
    informe = rules.evaluar(factura_valida)
    segunda = copy.deepcopy(factura_valida)
    resultado = confidence.puntuar(factura_valida, informe, segunda_pasada=segunda, umbral=0.85)
    assert resultado.decision == "auto_approve"
    assert resultado.por_campo["total"].acuerdo == 1.0


def test_desacuerdo_en_campo_critico_fuerza_revision(factura_valida):
    informe = rules.evaluar(factura_valida)
    segunda = copy.deepcopy(factura_valida)
    segunda.total = segunda.total + Decimal("10")
    resultado = confidence.puntuar(factura_valida, informe, segunda_pasada=segunda, umbral=0.85)
    assert resultado.por_campo["total"].acuerdo == 0.0
    assert resultado.por_campo["total"].score < confidence.UMBRAL_CAMPO_CRITICO
    assert resultado.decision == "review"


def test_errores_de_reglas_fuerzan_revision(factura_valida):
    factura_valida.emisor.nif = "B12345678"  # control incorrecto
    informe = rules.evaluar(factura_valida)
    resultado = confidence.puntuar(factura_valida, informe, umbral=0.85)
    assert resultado.decision == "review"
    assert resultado.por_campo["emisor.nif"].reglas == 0.0


def test_campo_ausente_puntua_menos(factura_valida):
    factura_valida.fecha_vencimiento = None
    informe = rules.evaluar(factura_valida)
    resultado = confidence.puntuar(factura_valida, informe, umbral=0.85)
    assert resultado.por_campo["fecha_vencimiento"].presente is False
    assert resultado.por_campo["fecha_vencimiento"].score < 1.0


def test_sin_segunda_pasada_por_fallo_no_hay_auto_aprobacion(factura_valida):
    """Con self-consistency activa y la segunda pasada fallida no hay acuerdo: se puntúa
    como desacuerdo en todo, no como si self-consistency estuviera desactivada."""
    informe = rules.evaluar(factura_valida)
    resultado = confidence.puntuar(
        factura_valida, informe, umbral=0.85, segunda_pasada_fallida=True
    )
    assert all(campo.acuerdo == 0.0 for campo in resultado.por_campo.values())
    assert resultado.por_campo["total"].score < confidence.UMBRAL_CAMPO_CRITICO
    assert resultado.decision == "review"


def test_sin_fecha_de_emision_no_se_auto_aprueba(factura_valida):
    """Sin fecha solo hay un warning (W_SIN_FECHA_EMISION) y el score global se quedaba
    en 0.916, por encima del umbral: la factura se auto-aprobaba sin la fecha, que es
    obligatoria y la pide el libro registro."""
    factura_valida.fecha_emision = None
    factura_valida.fecha_vencimiento = None  # que no salte W_VENCIMIENTO_ANTERIOR
    informe = rules.evaluar(factura_valida)
    assert informe.ok
    resultado = confidence.puntuar(factura_valida, informe, umbral=0.85)
    assert resultado.global_score >= 0.85
    assert resultado.por_campo["fecha_emision"].score < confidence.UMBRAL_CAMPO_CRITICO
    assert resultado.decision == "review"


def test_desacuerdo_en_la_fecha_de_emision_fuerza_revision(factura_valida):
    informe = rules.evaluar(factura_valida)
    segunda = copy.deepcopy(factura_valida)
    segunda.fecha_emision = date(2020, 1, 1)
    resultado = confidence.puntuar(factura_valida, informe, segunda_pasada=segunda, umbral=0.85)
    assert resultado.por_campo["fecha_emision"].acuerdo == 0.0
    assert resultado.decision == "review"
