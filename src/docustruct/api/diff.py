"""Diff campo a campo entre dos versiones de la factura (para ``corrections``)."""

import json
from typing import Any


def aplanar(objeto: Any, prefijo: str = "") -> dict[str, Any]:
    """Aplana un dict/list anidado en rutas tipo ``emisor.nif`` o ``lineas[0].importe``."""
    plano: dict[str, Any] = {}
    if isinstance(objeto, dict):
        for clave, valor in objeto.items():
            ruta = f"{prefijo}.{clave}" if prefijo else clave
            plano.update(aplanar(valor, ruta))
    elif isinstance(objeto, list):
        for indice, valor in enumerate(objeto):
            plano.update(aplanar(valor, f"{prefijo}[{indice}]"))
    else:
        plano[prefijo] = objeto
    return plano


def diferencias(antes: dict, despues: dict) -> list[tuple[str, str | None, str | None]]:
    """Lista de ``(campo, valor_anterior, valor_nuevo)`` serializados como JSON."""
    plano_antes = aplanar(antes)
    plano_despues = aplanar(despues)
    cambios: list[tuple[str, str | None, str | None]] = []
    for campo in sorted(plano_antes.keys() | plano_despues.keys()):
        viejo = plano_antes.get(campo)
        nuevo = plano_despues.get(campo)
        if viejo != nuevo:
            cambios.append(
                (
                    campo,
                    None if campo not in plano_antes else json.dumps(viejo, ensure_ascii=False),
                    None if campo not in plano_despues else json.dumps(nuevo, ensure_ascii=False),
                )
            )
    return cambios
