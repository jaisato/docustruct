"""Encolado de trabajos de extracción en RQ (o ejecución inline sin Redis).

Si Redis no está disponible al encolar, el fallo llega a la API como una de dos
excepciones del dominio, para que responda 503 como con el almacén de originales
caído y sepa si puede deshacer la subida:

* ``ColaNoDisponible``: el fallo es anterior al envío del trabajo (la conexión,
  la autenticación o el ``PING`` previo fallan: Redis caído, cargando el dataset,
  credenciales rechazadas, tiempo de espera agotado). Con certeza no hay trabajo.
* ``TrabajoSinConfirmar`` (subclase de la anterior): el ``enqueue`` se envió y la
  respuesta no llegó (conexión cortada, tiempo de espera agotado). Redis puede
  haberlo encolado, y un worker puede estar ya procesando la factura: no hay
  nada que deshacer con seguridad.

Sus mensajes llevan solo la clase del error de redis-py: ni la URL de Redis (con
su contraseña) ni la factura.
"""

from docustruct.config import get_settings


class ColaNoDisponible(Exception):
    """La cola de trabajos (Redis) no está disponible: el trabajo no se ha llegado a enviar."""


class TrabajoSinConfirmar(ColaNoDisponible):
    """El trabajo se envió a Redis y la respuesta no llegó: puede estar encolado o no."""


def encolar_procesamiento(invoice_id: str) -> str:
    """Encola el procesamiento de una factura y devuelve el id del job.

    Con ``DS_QUEUE_INLINE=true`` el trabajo se ejecuta en el mismo proceso
    (tests, demos y el Space no necesitan Redis). Con RQ, lanza
    ``ColaNoDisponible`` si Redis no responde antes de enviar el trabajo y
    ``TrabajoSinConfirmar`` si falla después de enviarlo; cualquier otro fallo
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

    # ConnectionError de redis-py (no el de Python) cubre también sus subclases:
    # BusyLoadingError, AuthenticationError, MaxConnectionsError... Su mensaje lleva
    # el host y el puerto: aquí solo se cita la clase.
    conexion = Redis.from_url(ajustes.redis_url)
    try:
        # Abre la conexión y autentica sin encolar nada: lo que falle aquí es
        # anterior al envío del trabajo, y la API puede deshacer la subida.
        conexion.ping()
    except (ErrorConexionRedis, TiempoAgotadoRedis) as excepcion:
        raise ColaNoDisponible(
            f"Cola de procesamiento no disponible ({type(excepcion).__name__})"
        ) from excepcion
    cola = Queue(ajustes.queue_name, connection=conexion)  # sin E/S: solo calcula claves
    try:
        trabajo = cola.enqueue(
            "docustruct.intake.jobs.procesar_factura", invoice_id, job_timeout=600
        )
    except (ErrorConexionRedis, TiempoAgotadoRedis) as excepcion:
        # Con la conexión ya abierta, el fallo puede llegar después de que Redis
        # ejecutara el enqueue: no se sabe si el trabajo existe. En RQ 3, enqueue
        # hace primero un SADD del nombre de la cola (registro de colas, no el
        # trabajo) y lee INFO para la versión del servidor, y solo después guarda el
        # trabajo y lo empuja a la lista en un único MULTI/EXEC: un fallo en esas
        # dos primeras llamadas es en realidad anterior a la entrega, pero no se
        # distingue desde fuera y se trata igual, del lado conservador (la factura
        # se conserva). Lo que no ocurre nunca es lo contrario: nada posterior a la
        # entrega llega como ColaNoDisponible, porque antes del enqueue solo hay el
        # PING y la construcción de la cola.
        raise TrabajoSinConfirmar(
            f"La cola no ha confirmado el trabajo ({type(excepcion).__name__})"
        ) from excepcion
    return trabajo.id
