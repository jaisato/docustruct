"""Modelo Pydantic de una factura española extraída de un documento.

El modelo cumple tres papeles:

1. **Contrato de extracción**: su JSON Schema se incrusta en el prompt del VLM
   (y en ``response_format: json_schema`` / ``guided_json`` si el backend lo
   soporta) para forzar salida estructurada.
2. **Validación de parseo**: toda respuesta del VLM debe validar contra él
   antes de pasar a las reglas de negocio.
3. **Esquema versionado**: ``schemas/factura.schema.json`` se genera con
   ``docustruct-export-schema`` y se versiona en el repo (``SCHEMA_VERSION``).

Los importes usan ``Decimal`` (nunca ``float``) para que los cuadres contables
sean exactos. Las fechas aceptan tanto ISO (``2026-01-31``) como el formato
español habitual (``31/01/2026``).
"""

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from docustruct.validate.nif import validar_nif

#: Versión semántica del esquema. Incrementar en cambios incompatibles.
SCHEMA_VERSION = "1.0.0"

_RE_FECHA_ES = re.compile(r"^(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})$")


def _convertir_fecha(valor: Any) -> Any:
    """Acepta fechas ISO o españolas (``31/01/2026``); deja pasar el resto."""
    if isinstance(valor, str):
        texto = valor.strip()
        if not texto:
            return None
        coincidencia = _RE_FECHA_ES.match(texto)
        if coincidencia:
            dia, mes, anio = (int(g) for g in coincidencia.groups())
            return date(anio, mes, dia)
        try:
            return datetime.strptime(texto, "%Y-%m-%d").date()
        except ValueError:
            return valor
    return valor


class Parte(BaseModel):
    """Una de las partes de la factura (emisor o receptor)."""

    nombre: str = Field(description="Razón social o nombre completo")
    nif: str | None = Field(
        default=None,
        description="NIF/CIF/NIE tal y como aparece, sin espacios ni guiones (p. ej. B63272603)",
    )
    direccion: str | None = Field(default=None, description="Dirección postal completa")

    @field_validator("nif", mode="before")
    @classmethod
    def _limpiar_nif(cls, valor: Any) -> Any:
        if isinstance(valor, str):
            limpio = re.sub(r"[\s.\-]", "", valor).upper()
            # Muchas facturas imprimen el NIF-IVA intracomunitario de la empresa
            # española («NIF: ESB63272603») y el modelo lo copia tal cual: con el «ES»
            # delante no validaba (E_NIF_*_INVALIDO) y la factura iba siempre a
            # revisión. El NIF es lo que sigue al código de país, si valida; ningún NIF
            # español empieza por «ES» (tras una E de CIF van dígitos).
            if limpio.startswith("ES") and validar_nif(limpio[2:]):
                limpio = limpio[2:]
            return limpio or None
        return valor


class LineaFactura(BaseModel):
    """Línea de detalle de la factura (base imponible sin IVA en ``importe``)."""

    descripcion: str = Field(description="Concepto o descripción de la línea")
    cantidad: Decimal = Field(default=Decimal("1"), description="Unidades")
    precio_unitario: Decimal = Field(description="Precio unitario sin IVA")
    tipo_iva: Decimal = Field(description="Tipo de IVA en porcentaje (21, 10, 4 o 0)")
    importe: Decimal = Field(description="Importe de la línea sin IVA (cantidad x precio)")


class DesgloseIva(BaseModel):
    """Desglose por tipo de IVA: base imponible, cuota y recargo de equivalencia opcional."""

    tipo_iva: Decimal = Field(description="Tipo de IVA en porcentaje")
    base: Decimal = Field(description="Base imponible sujeta a este tipo")
    cuota: Decimal = Field(description="Cuota de IVA (base x tipo / 100)")
    tipo_recargo: Decimal | None = Field(
        default=None, description="Tipo de recargo de equivalencia si aplica (5.2, 1.4, 0.5)"
    )
    cuota_recargo: Decimal | None = Field(
        default=None, description="Cuota del recargo de equivalencia si aplica"
    )


class FacturaExtraida(BaseModel):
    """Factura española completa extraída de un PDF o imagen."""

    model_config = ConfigDict(
        json_schema_extra={
            "$id": "https://github.com/jaisato/docustruct/schemas/factura.schema.json",
            "version": SCHEMA_VERSION,
        }
    )

    emisor: Parte = Field(description="Quien emite la factura")
    receptor: Parte = Field(description="Cliente o destinatario")
    numero_factura: str = Field(description="Número o serie de la factura tal y como aparece")
    fecha_emision: date | None = Field(default=None, description="Fecha de emisión (ISO)")
    fecha_vencimiento: date | None = Field(default=None, description="Fecha de vencimiento (ISO)")
    lineas: list[LineaFactura] = Field(default_factory=list, description="Líneas de detalle")
    desglose_iva: list[DesgloseIva] = Field(
        default_factory=list, description="Bases y cuotas por cada tipo de IVA presente"
    )
    total: Decimal = Field(description="Importe total de la factura (bases + cuotas + recargos)")
    moneda: str = Field(default="EUR", description="Moneda (código ISO 4217)")
    observaciones: str | None = Field(default=None, description="Notas o menciones legales")

    _convertir_fechas = field_validator("fecha_emision", "fecha_vencimiento", mode="before")(
        _convertir_fecha
    )


def _simplificar_decimales(nodo: Any) -> Any:
    """Convierte los ``anyOf [number, string]`` que Pydantic genera para ``Decimal``
    en un simple ``{"type": "number"}``.

    Algunos motores de guided decoding (outlines/xgrammar) trabajan mejor con
    esquemas sin ``anyOf`` para los importes; el modelo Pydantic sigue aceptando
    número o cadena al validar.
    """
    if isinstance(nodo, dict):
        variantes = nodo.get("anyOf")
        if isinstance(variantes, list):
            tipos = [v.get("type") for v in variantes if isinstance(v, dict)]
            if sorted(t for t in tipos if t) == ["number", "string"] and len(variantes) == 2:
                nuevo = {k: v for k, v in nodo.items() if k != "anyOf"}
                nuevo["type"] = "number"
                return nuevo
        return {k: _simplificar_decimales(v) for k, v in nodo.items()}
    if isinstance(nodo, list):
        return [_simplificar_decimales(v) for v in nodo]
    return nodo


def esquema_para_vlm() -> dict[str, Any]:
    """JSON Schema de :class:`FacturaExtraida` simplificado para el backend VLM."""
    return _simplificar_decimales(FacturaExtraida.model_json_schema())
