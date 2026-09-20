"""Encolado de trabajos de extracción en RQ (o ejecución inline sin Redis)."""

from docustruct.config import get_settings


def encolar_procesamiento(invoice_id: str) -> str:
    """Encola el procesamiento de una factura y devuelve el id del job.

    Con ``DS_QUEUE_INLINE=true`` el trabajo se ejecuta en el mismo proceso
    (tests, demos y el Space no necesitan Redis).
    """
    ajustes = get_settings()
    if ajustes.queue_inline:
        from docustruct.intake.jobs import procesar_factura  # import tardío (ciclo)

        procesar_factura(invoice_id)
        return "inline"

    from redis import Redis  # import perezoso
    from rq import Queue

    cola = Queue(ajustes.queue_name, connection=Redis.from_url(ajustes.redis_url))
    trabajo = cola.enqueue(
        "docustruct.intake.jobs.procesar_factura", invoice_id, job_timeout=600
    )
    return trabajo.id
