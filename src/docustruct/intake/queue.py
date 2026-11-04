"""Encolado de trabajos de extracción en RQ (o ejecución inline sin Redis).

Si Redis no está disponible al encolar (conexión rechazada o cortada, servidor
cargando el dataset, credenciales rechazadas, tiempo de espera agotado), el
fallo llega como ``ColaNoDisponible``, para que la API responda 503 como con
el almacén de originales caído. Su mensaje lleva solo la clase del error de
redis-py: ni la URL de Redis (con su contraseña) ni la factura.
"""

from docustruct.config import get_settings


class ColaNoDisponible(Exception):
    """La cola de trabajos (Redis) no acepta el trabajo: el cliente puede reintentar."""


def encolar_procesamiento(invoice_id: str) -> str:
    """Encola el procesamiento de una factura y devuelve el id del job.

    Con ``DS_QUEUE_INLINE=true`` el trabajo se ejecuta en el mismo proceso
    (tests, demos y el Space no necesitan Redis). Con RQ, lanza
    ``ColaNoDisponible`` si Redis no está disponible; cualquier otro fallo
    (una ``DS_REDIS_URL`` que no es una URL, por ejemplo) se propaga tal cual.
    """
    ajustes = get_settings()
    if ajustes.queue_inline:
        from docustruct.intake.jobs import procesar_factura  # import tardío (ciclo)

        procesar_factura(invoice_id)
        return "inline"

    from redis import Redis  # import perezoso
    from redis.exceptions import ConnectionError as ErrorConexionRedis
    from redis.exceptions import TimeoutError as TiempoAgotadoRedis
    from rq import Queue

    cola = Queue(ajustes.queue_name, connection=Redis.from_url(ajustes.redis_url))
    try:
        trabajo = cola.enqueue(
            "docustruct.intake.jobs.procesar_factura", invoice_id, job_timeout=600
        )
    except (ErrorConexionRedis, TiempoAgotadoRedis) as excepcion:
        # ConnectionError de redis-py (no el de Python) cubre también sus subclases:
        # BusyLoadingError, AuthenticationError, MaxConnectionsError... Su mensaje
        # lleva el host y el puerto: aquí solo se cita la clase.
        raise ColaNoDisponible(
            f"Cola de procesamiento no disponible ({type(excepcion).__name__})"
        ) from excepcion
    return trabajo.id
