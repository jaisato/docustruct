"""Notificación opcional por webhook al terminar el procesamiento.

Si ``DS_WEBHOOK_URL`` está definida se hace un POST *best-effort* (los fallos
se ignoran y quedan en el log: el webhook nunca debe tumbar el pipeline).
"""

import logging

import httpx

from docustruct.config import get_settings

logger = logging.getLogger(__name__)


def notificar_webhook(carga: dict) -> bool:
    """Envía la carga al webhook configurado. Devuelve True si se envió."""
    ajustes = get_settings()
    if not ajustes.webhook_url:
        return False
    try:
        respuesta = httpx.post(ajustes.webhook_url, json=carga, timeout=5.0)
        respuesta.raise_for_status()
        return True
    except Exception as excepcion:  # noqa: BLE001 - best-effort deliberado
        logger.warning("Webhook fallido hacia %s: %s", ajustes.webhook_url, excepcion)
        return False
