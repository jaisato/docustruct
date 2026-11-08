"""Notificación opcional por webhook al terminar el procesamiento.

Si ``DS_WEBHOOK_URL`` está definida se hace un POST *best-effort* (los fallos
se ignoran y quedan en el log: el webhook nunca debe tumbar el pipeline).

La URL de un webhook suele ser un secreto en sí misma (Slack, Teams o Discord
llevan el token en la ruta, y otros servicios en la consulta o en
``usuario:contraseña@``): el log solo nombra el esquema y el host de destino y
el motivo del fallo, nunca la URL completa ni el mensaje de httpx, que la repite.
"""

import logging
from urllib.parse import urlsplit

import httpx

from docustruct.config import get_settings

logger = logging.getLogger(__name__)


def destino_para_log(url: str) -> str:
    """Esquema y host (con puerto) de ``url``: sin credenciales, ruta ni consulta."""
    try:
        partes = urlsplit(url)
        host = partes.hostname or "?"
        puerto = f":{partes.port}" if partes.port else ""
    except ValueError:  # puerto no numérico u otra URL mal formada
        return "<URL no válida>"
    return f"{partes.scheme or '?'}://{host}{puerto}"


def motivo_fallo_http(excepcion: Exception) -> str:
    """Motivo de un fallo de httpx sin la URL: estado HTTP o clase de la excepción."""
    if isinstance(excepcion, httpx.HTTPStatusError):
        return f"HTTP {excepcion.response.status_code}"
    return type(excepcion).__name__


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
        logger.warning(
            "Webhook fallido hacia %s: %s",
            destino_para_log(ajustes.webhook_url),
            motivo_fallo_http(excepcion),
        )
        return False
