"""Cuadre contable de la factura: líneas -> bases -> cuotas -> total.

Comprobaciones (todas con aritmética ``Decimal`` y redondeo *half-up* a
céntimos, que es el redondeo mercantil habitual):

1. Cada línea: ``cantidad x precio_unitario == importe`` (± tolerancia).
2. Bases por tipo de IVA: la suma de importes de las líneas de cada tipo debe
   coincidir con la base declarada en el desglose.
3. Cuotas: ``base x tipo / 100 == cuota`` (± tolerancia).
4. Recargo de equivalencia: su presencia se señala como *warning* (habitual en
   comercio minorista) y su cuota se cuadra contra la base.
5. Total: suma de bases + cuotas + recargos == total declarado (± tolerancia).

La tolerancia se expresa en céntimos y es configurable (``DS_TOLERANCIA_CENTIMOS``).
"""

from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING

from docustruct.validate.report import Problema

if TYPE_CHECKING:  # pragma: no cover - solo para tipado
    from docustruct.schemas.factura import FacturaExtraida

DOS_DECIMALES = Decimal("0.01")

#: Tipos de IVA vigentes en régimen general español.
TIPOS_IVA_CONOCIDOS = (Decimal("21"), Decimal("10"), Decimal("4"), Decimal("0"))

#: Recargo de equivalencia oficial asociado a cada tipo de IVA.
RECARGO_OFICIAL = {
    Decimal("21"): Decimal("5.2"),
    Decimal("10"): Decimal("1.4"),
    Decimal("4"): Decimal("0.5"),
}


def redondear(valor: Decimal) -> Decimal:
    """Redondeo mercantil a céntimos (half-up)."""
    return valor.quantize(DOS_DECIMALES, rounding=ROUND_HALF_UP)


def comprobar_cuadre(
    factura: "FacturaExtraida", tolerancia_centimos: int = 2
) -> tuple[list[Problema], list[Problema]]:
    """Comprueba el cuadre completo y devuelve ``(errores, warnings)``."""
    errores: list[Problema] = []
    warnings: list[Problema] = []
    tolerancia = Decimal(tolerancia_centimos) / 100

    def descuadra(a: Decimal, b: Decimal) -> bool:
        return abs(a - b) > tolerancia

    if not factura.lineas:
        errores.append(
            Problema(codigo="E_SIN_LINEAS", campo="lineas", mensaje="La factura no tiene líneas")
        )
        return errores, warnings

    # 1) Importe de cada línea y tipos de IVA conocidos
    bases_calculadas: dict[Decimal, Decimal] = {}
    for indice, linea in enumerate(factura.lineas):
        esperado = redondear(linea.cantidad * linea.precio_unitario)
        if descuadra(esperado, linea.importe):
            errores.append(
                Problema(
                    codigo="E_LINEA_IMPORTE",
                    campo=f"lineas[{indice}].importe",
                    mensaje=(
                        f"Línea {indice + 1}: {linea.cantidad} x {linea.precio_unitario} "
                        f"= {esperado}, pero el importe declarado es {linea.importe}"
                    ),
                )
            )
        if linea.tipo_iva not in TIPOS_IVA_CONOCIDOS:
            warnings.append(
                Problema(
                    codigo="W_TIPO_IVA_DESCONOCIDO",
                    campo=f"lineas[{indice}].tipo_iva",
                    mensaje=f"Tipo de IVA inusual en la línea {indice + 1}: {linea.tipo_iva}%",
                )
            )
        bases_calculadas[linea.tipo_iva] = (
            bases_calculadas.get(linea.tipo_iva, Decimal("0")) + linea.importe
        )

    # 2) y 3) Bases y cuotas del desglose
    tipos_declarados = {desglose.tipo_iva for desglose in factura.desglose_iva}
    total_esperado = Decimal("0")
    for posicion, desglose in enumerate(factura.desglose_iva):
        campo_base = f"desglose_iva[{posicion}]"
        base_calculada = bases_calculadas.get(desglose.tipo_iva)
        if base_calculada is None:
            warnings.append(
                Problema(
                    codigo="W_BASE_SIN_LINEAS",
                    campo=f"{campo_base}.base",
                    mensaje=(
                        f"El desglose declara IVA {desglose.tipo_iva}% "
                        "pero ninguna línea usa ese tipo"
                    ),
                )
            )
        elif descuadra(redondear(base_calculada), desglose.base):
            errores.append(
                Problema(
                    codigo="E_BASE_DESCUADRADA",
                    campo=f"{campo_base}.base",
                    mensaje=(
                        f"Base al {desglose.tipo_iva}%: líneas suman "
                        f"{redondear(base_calculada)}, desglose declara {desglose.base}"
                    ),
                )
            )
        cuota_esperada = redondear(desglose.base * desglose.tipo_iva / 100)
        if descuadra(cuota_esperada, desglose.cuota):
            errores.append(
                Problema(
                    codigo="E_CUOTA_DESCUADRADA",
                    campo=f"{campo_base}.cuota",
                    mensaje=(
                        f"Cuota al {desglose.tipo_iva}%: esperada {cuota_esperada}, "
                        f"declarada {desglose.cuota}"
                    ),
                )
            )
        total_esperado += desglose.base + desglose.cuota

        # 4) Recargo de equivalencia
        if desglose.tipo_recargo is not None or desglose.cuota_recargo is not None:
            warnings.append(
                Problema(
                    codigo="W_RECARGO_EQUIVALENCIA",
                    campo=f"{campo_base}.tipo_recargo",
                    mensaje=(
                        "Recargo de equivalencia detectado "
                        f"(tipo {desglose.tipo_recargo}%): revisar régimen del receptor"
                    ),
                )
            )
        if desglose.tipo_recargo is not None:
            oficial = RECARGO_OFICIAL.get(desglose.tipo_iva)
            if oficial is not None and desglose.tipo_recargo != oficial:
                warnings.append(
                    Problema(
                        codigo="W_RECARGO_NO_OFICIAL",
                        campo=f"{campo_base}.tipo_recargo",
                        mensaje=(
                            f"Recargo {desglose.tipo_recargo}% no coincide con el oficial "
                            f"({oficial}%) para IVA {desglose.tipo_iva}%"
                        ),
                    )
                )
            if desglose.cuota_recargo is not None:
                recargo_esperado = redondear(desglose.base * desglose.tipo_recargo / 100)
                if descuadra(recargo_esperado, desglose.cuota_recargo):
                    errores.append(
                        Problema(
                            codigo="E_RECARGO_DESCUADRADO",
                            campo=f"{campo_base}.cuota_recargo",
                            mensaje=(
                                f"Cuota de recargo esperada {recargo_esperado}, "
                                f"declarada {desglose.cuota_recargo}"
                            ),
                        )
                    )
        if desglose.cuota_recargo is not None:
            total_esperado += desglose.cuota_recargo

    # Tipos usados en líneas pero ausentes del desglose
    for tipo, base in sorted(bases_calculadas.items()):
        if tipo not in tipos_declarados:
            errores.append(
                Problema(
                    codigo="E_BASE_FALTANTE",
                    campo="desglose_iva",
                    mensaje=(
                        f"Hay líneas al {tipo}% (base {redondear(base)}) "
                        "sin entrada en el desglose de IVA"
                    ),
                )
            )

    # 5) Total
    if factura.desglose_iva and descuadra(redondear(total_esperado), factura.total):
        errores.append(
            Problema(
                codigo="E_TOTAL_DESCUADRADO",
                campo="total",
                mensaje=(
                    f"Total esperado {redondear(total_esperado)} "
                    f"(bases + cuotas + recargos), declarado {factura.total}"
                ),
            )
        )

    return errores, warnings
