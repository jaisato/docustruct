"""Score de confianza por campo y decisión auto-aprobación vs revisión humana.

Para cada campo relevante se combinan tres señales deterministas:

a) **Acuerdo entre pasadas** (*self-consistency*, opcional): si el VLM produce
   el mismo valor en dos pasadas independientes, la probabilidad de error cae
   drásticamente.
b) **Reglas de negocio**: un campo implicado en un error de validación (NIF con
   control incorrecto, total descuadrado...) puntúa 0; en un warning, 0.5.
c) **Presencia/completitud**: un campo vacío no puede tener confianza alta.

Fórmula (pesos fijos, documentados en el ADR-0002):

* con self-consistency:  ``0.25*presencia + 0.45*reglas + 0.30*acuerdo``
* sin self-consistency:  ``0.35*presencia + 0.65*reglas``

El score global es la media ponderada (los campos críticos pesan más) y la
decisión es ``review`` si hay errores de reglas, si el global no llega al
umbral (``DS_UMBRAL_AUTO_APROBACION``) o si algún campo crítico queda por
debajo de 0.8.

Si self-consistency está activa y la segunda pasada no da resultado (JSON que
no valida tras los reintentos, backend que corta), no hay acuerdo que medir:
cuenta como desacuerdo en todos los campos (``segunda_pasada_fallida``), así
que los críticos quedan por debajo de 0.8 y la factura va a revisión.
"""

from typing import Literal

from pydantic import BaseModel

from docustruct.config import get_settings
from docustruct.schemas.factura import FacturaExtraida
from docustruct.validate.report import ValidationReport

#: Campos evaluados (las líneas se comparan como conjunto).
CAMPOS = (
    "numero_factura",
    "fecha_emision",
    "fecha_vencimiento",
    "emisor.nombre",
    "emisor.nif",
    "receptor.nombre",
    "receptor.nif",
    "lineas",
    "total",
)

#: Peso de cada campo en el score global (1 si no aparece).
PESOS = {"total": 3, "emisor.nif": 3, "numero_factura": 2, "fecha_emision": 2, "lineas": 2}

#: Campos que fuerzan revisión si su score individual baja de este umbral. La fecha
#: de emisión es obligatoria en toda factura (RD 1619/2012, art. 6 y 7) y la pide el
#: libro registro: sin ella en la lista, una factura sin fecha (solo un warning) se
#: quedaba en 0.92 de score global y se auto-aprobaba.
CAMPOS_CRITICOS = ("total", "emisor.nif", "numero_factura", "fecha_emision")
UMBRAL_CAMPO_CRITICO = 0.8


class ConfianzaCampo(BaseModel):
    """Desglose de la confianza de un campo."""

    score: float
    presente: bool
    reglas: float
    acuerdo: float | None = None


class ResultadoConfianza(BaseModel):
    """Confianza por campo, score global y decisión final."""

    por_campo: dict[str, ConfianzaCampo]
    global_score: float
    decision: Literal["auto_approve", "review"]


def _valor(factura: FacturaExtraida, campo: str):
    objeto = factura
    for parte in campo.split("."):
        objeto = getattr(objeto, parte)
        if objeto is None:
            return None
    return objeto


def _presente(valor) -> bool:
    if valor is None:
        return False
    if isinstance(valor, str):
        return bool(valor.strip())
    if isinstance(valor, list):
        return len(valor) > 0
    return True


def _clave_lineas(factura: FacturaExtraida) -> list[tuple]:
    return sorted(
        (
            linea.descripcion.strip().casefold(),
            linea.importe,
            linea.cantidad,
            linea.precio_unitario,
            linea.tipo_iva,
        )
        for linea in factura.lineas
    )


def _iguales(campo: str, a: FacturaExtraida, b: FacturaExtraida) -> bool:
    if campo == "lineas":
        return _clave_lineas(a) == _clave_lineas(b)
    valor_a, valor_b = _valor(a, campo), _valor(b, campo)
    if isinstance(valor_a, str) and isinstance(valor_b, str):
        return valor_a.strip().casefold() == valor_b.strip().casefold()
    return valor_a == valor_b


def puntuar(
    factura: FacturaExtraida,
    informe: ValidationReport,
    segunda_pasada: FacturaExtraida | None = None,
    umbral: float | None = None,
    *,
    segunda_pasada_fallida: bool = False,
) -> ResultadoConfianza:
    """Calcula la confianza por campo y decide auto-aprobación o revisión.

    ``segunda_pasada_fallida``: self-consistency activa sin segunda pasada. Se
    puntúa con la fórmula de self-consistency y acuerdo 0, no con la de sin
    self-consistency, que podría auto-aprobar sin el acuerdo que se pidió.
    """
    if umbral is None:
        umbral = get_settings().umbral_auto_aprobacion

    por_campo: dict[str, ConfianzaCampo] = {}
    suma_ponderada = 0.0
    suma_pesos = 0.0

    for campo in CAMPOS:
        presencia = 1.0 if _presente(_valor(factura, campo)) else 0.0
        match informe.severidad_de(campo):
            case "error":
                reglas = 0.0
            case "warning":
                reglas = 0.5
            case _:
                reglas = 1.0

        acuerdo: float | None = None
        if segunda_pasada is not None or segunda_pasada_fallida:
            coincide = segunda_pasada is not None and _iguales(campo, factura, segunda_pasada)
            acuerdo = 1.0 if coincide else 0.0
            score = 0.25 * presencia + 0.45 * reglas + 0.30 * acuerdo
        else:
            score = 0.35 * presencia + 0.65 * reglas

        score = round(score, 3)
        por_campo[campo] = ConfianzaCampo(
            score=score, presente=presencia == 1.0, reglas=reglas, acuerdo=acuerdo
        )
        peso = PESOS.get(campo, 1)
        suma_ponderada += peso * score
        suma_pesos += peso

    global_score = round(suma_ponderada / suma_pesos, 3) if suma_pesos else 0.0
    criticos_bajos = any(
        por_campo[campo].score < UMBRAL_CAMPO_CRITICO for campo in CAMPOS_CRITICOS
    )
    auto = informe.ok and global_score >= umbral and not criticos_bajos
    return ResultadoConfianza(
        por_campo=por_campo,
        global_score=global_score,
        decision="auto_approve" if auto else "review",
    )
