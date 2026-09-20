"""Parseo robusto de las respuestas del VLM.

Los VLM pequeños no siempre devuelven JSON limpio: a veces lo envuelven en un
bloque markdown, a veces añaden texto antes o después. Este módulo intenta, en
orden:

1. ``json.loads`` directo sobre la respuesta completa.
2. Bloques cercados `` ```json ... ``` `` (o ``` sin etiqueta).
3. Primer objeto ``{...}`` balanceado dentro del texto (respetando cadenas).

Si nada funciona lanza :class:`ErrorParseo`; el cliente VLM usará ese error
como *feedback* en el reintento.
"""

import json
import re
from typing import Any

from docustruct.schemas.factura import FacturaExtraida

_RE_BLOQUE_CERCADO = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


class ErrorParseo(ValueError):
    """La respuesta del modelo no contiene un objeto JSON interpretable."""


def _primer_objeto_balanceado(texto: str) -> str | None:
    """Devuelve el primer ``{...}`` con llaves balanceadas (ignora llaves en cadenas)."""
    inicio = texto.find("{")
    while inicio != -1:
        profundidad = 0
        en_cadena = False
        escape = False
        for posicion in range(inicio, len(texto)):
            caracter = texto[posicion]
            if en_cadena:
                if escape:
                    escape = False
                elif caracter == "\\":
                    escape = True
                elif caracter == '"':
                    en_cadena = False
            elif caracter == '"':
                en_cadena = True
            elif caracter == "{":
                profundidad += 1
            elif caracter == "}":
                profundidad -= 1
                if profundidad == 0:
                    return texto[inicio : posicion + 1]
        inicio = texto.find("{", inicio + 1)
    return None


def extraer_bloque_json(texto: str) -> dict[str, Any]:
    """Localiza y decodifica el objeto JSON contenido en ``texto``."""
    if not texto or not texto.strip():
        raise ErrorParseo("Respuesta vacía del modelo")

    candidatos: list[str] = [texto.strip()]
    candidatos.extend(bloque.strip() for bloque in _RE_BLOQUE_CERCADO.findall(texto))
    objeto = _primer_objeto_balanceado(texto)
    if objeto:
        candidatos.append(objeto)

    for candidato in candidatos:
        try:
            datos = json.loads(candidato)
        except json.JSONDecodeError:
            continue
        if isinstance(datos, dict):
            return datos
    raise ErrorParseo("No se encontró ningún objeto JSON válido en la respuesta")


def parsear_factura(texto: str) -> FacturaExtraida:
    """Convierte la respuesta cruda del VLM en :class:`FacturaExtraida`.

    Lanza :class:`ErrorParseo` si no hay JSON, o ``pydantic.ValidationError``
    si el JSON no cumple el esquema (ambos se usan como feedback de reintento).
    """
    return FacturaExtraida.model_validate(extraer_bloque_json(texto))
