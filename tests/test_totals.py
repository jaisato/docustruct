"""Tests del cuadre contable (líneas -> bases -> cuotas -> total) y tolerancia."""

from decimal import Decimal

from docustruct.schemas.factura import DesgloseIva, FacturaExtraida, LineaFactura, Parte
from docustruct.validate.totals import comprobar_cuadre, redondear


def _factura_base(**cambios) -> FacturaExtraida:
    """Factura mínima que cuadra: 2 uds x 100 al 21% -> base 200, cuota 42, total 242."""
    datos = {
        "emisor": Parte(nombre="ACME SL", nif="B63272603"),
        "receptor": Parte(nombre="Cliente SA", nif="A28015865"),
        "numero_factura": "F-2026-0001",
        "fecha_emision": "2026-03-01",
        "lineas": [
            LineaFactura(
                descripcion="Servicio",
                cantidad=Decimal("2"),
                precio_unitario=Decimal("100.00"),
                tipo_iva=Decimal("21"),
                importe=Decimal("200.00"),
            )
        ],
        "desglose_iva": [
            DesgloseIva(tipo_iva=Decimal("21"), base=Decimal("200.00"), cuota=Decimal("42.00"))
        ],
        "total": Decimal("242.00"),
    }
    datos.update(cambios)
    return FacturaExtraida(**datos)


def _codigos(problemas):
    return {problema.codigo for problema in problemas}


def test_cuadre_correcto_sin_problemas():
    errores, warnings = comprobar_cuadre(_factura_base())
    assert errores == [] and warnings == []


def test_redondeo_half_up():
    assert redondear(Decimal("1.005")) == Decimal("1.01")
    assert redondear(Decimal("1.004")) == Decimal("1.00")


def test_importe_de_linea_descuadrado():
    factura = _factura_base()
    factura.lineas[0].importe = Decimal("210.00")
    errores, _ = comprobar_cuadre(factura)
    assert "E_LINEA_IMPORTE" in _codigos(errores)
    assert any(error.campo == "lineas[0].importe" for error in errores)


def test_base_descuadrada_y_cuota_descuadrada():
    factura = _factura_base(
        desglose_iva=[
            DesgloseIva(tipo_iva=Decimal("21"), base=Decimal("190.00"), cuota=Decimal("42.00"))
        ]
    )
    errores, _ = comprobar_cuadre(factura)
    codigos = _codigos(errores)
    assert "E_BASE_DESCUADRADA" in codigos
    assert "E_CUOTA_DESCUADRADA" in codigos  # 190 * 21% = 39.90, no 42


def test_total_descuadrado_y_tipo_faltante_en_desglose():
    factura = _factura_base(total=Decimal("250.00"))
    errores, _ = comprobar_cuadre(factura)
    assert "E_TOTAL_DESCUADRADO" in _codigos(errores)

    factura2 = _factura_base(desglose_iva=[])
    errores2, _ = comprobar_cuadre(factura2)
    assert "E_BASE_FALTANTE" in _codigos(errores2)


def test_tolerancia_en_centimos():
    factura = _factura_base(total=Decimal("242.02"))  # +2 céntimos
    errores_tol2, _ = comprobar_cuadre(factura, tolerancia_centimos=2)
    assert "E_TOTAL_DESCUADRADO" not in _codigos(errores_tol2)
    errores_tol0, _ = comprobar_cuadre(factura, tolerancia_centimos=0)
    assert "E_TOTAL_DESCUADRADO" in _codigos(errores_tol0)


def test_recargo_equivalencia_como_warning():
    factura = _factura_base(
        desglose_iva=[
            DesgloseIva(
                tipo_iva=Decimal("21"),
                base=Decimal("200.00"),
                cuota=Decimal("42.00"),
                tipo_recargo=Decimal("5.2"),
                cuota_recargo=Decimal("10.40"),
            )
        ],
        total=Decimal("252.40"),
    )
    errores, warnings = comprobar_cuadre(factura)
    assert errores == []
    assert "W_RECARGO_EQUIVALENCIA" in _codigos(warnings)


def test_recargo_no_oficial_y_descuadrado():
    factura = _factura_base(
        desglose_iva=[
            DesgloseIva(
                tipo_iva=Decimal("21"),
                base=Decimal("200.00"),
                cuota=Decimal("42.00"),
                tipo_recargo=Decimal("1.4"),   # el oficial del 21% es 5.2
                cuota_recargo=Decimal("9.99"),  # 200*1.4% = 2.80
            )
        ],
        total=Decimal("254.79"),
    )
    errores, warnings = comprobar_cuadre(factura)
    assert "W_RECARGO_NO_OFICIAL" in _codigos(warnings)
    assert "E_RECARGO_DESCUADRADO" in _codigos(errores)


def test_sin_lineas_es_error():
    factura = _factura_base()
    factura.lineas = []
    errores, _ = comprobar_cuadre(factura)
    assert "E_SIN_LINEAS" in _codigos(errores)


def test_iva_desconocido_es_warning():
    factura = _factura_base()
    factura.lineas[0].tipo_iva = Decimal("15")
    factura.desglose_iva[0].tipo_iva = Decimal("15")
    factura.desglose_iva[0].cuota = Decimal("30.00")
    factura.total = Decimal("230.00")
    errores, warnings = comprobar_cuadre(factura)
    assert errores == []
    assert "W_TIPO_IVA_DESCONOCIDO" in _codigos(warnings)
