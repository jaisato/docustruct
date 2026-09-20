"""Tests del generador sintético: validez, cuadre exacto y determinismo."""

import json

from docustruct.schemas.factura import FacturaExtraida
from docustruct.synth.generator import generar_lote
from docustruct.validate import rules


def test_lote_sintetico_pasa_reglas_al_100(tmp_path):
    parejas = generar_lote(5, tmp_path / "synth", semilla=7)
    assert len(parejas) == 5
    for ruta_pdf, ruta_json in parejas:
        assert ruta_pdf.exists() and ruta_pdf.stat().st_size > 500
        assert ruta_pdf.read_bytes()[:5] == b"%PDF-"
        factura = FacturaExtraida.model_validate(
            json.loads(ruta_json.read_text(encoding="utf-8"))
        )
        informe = rules.evaluar(factura, tolerancia_centimos=0)
        assert informe.ok, f"{ruta_json.name}: {informe.errores}"
        assert informe.score == 1.0


def test_generador_es_determinista(tmp_path):
    parejas_a = generar_lote(3, tmp_path / "a", semilla=123)
    parejas_b = generar_lote(3, tmp_path / "b", semilla=123)
    for (_, json_a), (_, json_b) in zip(parejas_a, parejas_b, strict=True):
        assert json_a.read_text(encoding="utf-8") == json_b.read_text(encoding="utf-8")


def test_lote_con_recargo_solo_genera_warnings(tmp_path):
    parejas = generar_lote(3, tmp_path / "recargo", semilla=11, con_recargo=True)
    algun_recargo = False
    for _, ruta_json in parejas:
        factura = FacturaExtraida.model_validate(
            json.loads(ruta_json.read_text(encoding="utf-8"))
        )
        informe = rules.evaluar(factura, tolerancia_centimos=0)
        assert informe.ok
        if any(aviso.codigo == "W_RECARGO_EQUIVALENCIA" for aviso in informe.warnings):
            algun_recargo = True
    assert algun_recargo
