"""Job de procesamiento de una factura (ejecutado por el worker RQ o inline).

Pipeline completo: leer original -> preprocesar (PDF/imagen -> imágenes) ->
extraer con VLM (1 o 2 pasadas) -> validar reglas -> puntuar confianza ->
persistir extracción -> decidir estado (auto_approved / needs_review) ->
notificar webhook.
"""

import logging

import httpx

from docustruct.config import get_settings
from docustruct.db import base as db_base
from docustruct.db import models
from docustruct.extract import confidence
from docustruct.extract.vlm import ClienteVLM  # nombre a nivel de módulo: parcheable en tests
from docustruct.intake import storage
from docustruct.intake.webhooks import motivo_fallo_http, notificar_webhook
from docustruct.preprocess import documento_a_imagenes, imagen_a_base64_png
from docustruct.validate import rules

logger = logging.getLogger(__name__)


def error_para_guardar(excepcion: Exception) -> str:
    """Motivo del fallo que se guarda en la factura (lo devuelve la API y el webhook).

    Un fallo HTTP del VLM se resume en su estado o su clase: el mensaje de httpx
    lleva la URL completa del backend (``DS_VLM_BASE_URL``, con su usuario y
    contraseña si los incluye). El detalle completo queda en el log.
    """
    if isinstance(excepcion, httpx.HTTPError):
        return f"Backend VLM no disponible ({motivo_fallo_http(excepcion)})"
    return str(excepcion)[:2000]


#: Ruta del job que encola ``queue.encolar_procesamiento`` (la que guarda RQ).
NOMBRE_JOB = "docustruct.intake.jobs.procesar_factura"
MOTIVO_PROCESO_TERMINADO = (
    "El proceso que extraía la factura terminó de forma inesperada "
    "(memoria agotada o tiempo máximo del job); reintenta la subida"
)


def marcar_interrumpida(invoice_id: str, motivo: str = MOTIVO_PROCESO_TERMINADO) -> bool:
    """Deja en ``failed`` una factura cuyo job murió sin pasar por su ``except``.

    Si el proceso de RQ que ejecuta el job (work horse) muere (OOM con un PDF
    enorme, SIGKILL al agotar el tiempo del job estando en código nativo), el
    ``except`` de ``procesar_factura`` no llega a ejecutarse y la factura se
    quedaba en ``processing`` para siempre. Solo actúa si sigue en ``received``
    o ``processing``; notifica el webhook como cualquier otro fallo. Devuelve si
    cambió el estado.
    """
    db_base.init_db()
    with db_base.crear_sesion() as sesion:
        factura_db = sesion.get(models.Invoice, invoice_id)
        if factura_db is None or factura_db.status not in (models.RECEIVED, models.PROCESSING):
            return False
        factura_db.status = models.FAILED
        factura_db.error = motivo
        sesion.commit()
    logger.error("Factura %s marcada como fallida: %s", invoice_id, motivo)
    notificar_webhook({"invoice_id": invoice_id, "estado": models.FAILED, "error": motivo})
    return True


def procesar_factura(invoice_id: str) -> str:
    """Procesa la factura indicada y devuelve el estado final."""
    ajustes = get_settings()
    db_base.init_db()

    with db_base.crear_sesion() as sesion:
        factura_db = sesion.get(models.Invoice, invoice_id)
        if factura_db is None:
            raise ValueError(f"Factura desconocida: {invoice_id}")
        factura_db.status = models.PROCESSING
        sesion.commit()

        try:
            datos = storage.leer_original(factura_db.storage_key)
            imagenes = documento_a_imagenes(datos, factura_db.filename)
            imagenes_b64 = [imagen_a_base64_png(imagen) for imagen in imagenes]

            cliente = ClienteVLM()
            resultado = cliente.extraer(imagenes_b64)
            segunda, segunda_fallida = None, False
            if ajustes.self_consistency:
                try:
                    segunda = cliente.extraer(imagenes_b64).factura
                except Exception as excepcion:  # noqa: BLE001 - solo es una señal de confianza
                    # La segunda pasada solo mide el acuerdo: si falla, la primera, ya
                    # validada, no se pierde (antes la factura quedaba en failed y había
                    # que volver a subirla). Sin acuerdo va a revisión (confidence.puntuar).
                    logger.warning(
                        "Segunda pasada fallida en la factura %s, queda para revisión: %s",
                        invoice_id,
                        error_para_guardar(excepcion),
                    )
                    segunda_fallida = True

            informe = rules.evaluar(resultado.factura)
            conf = confidence.puntuar(
                resultado.factura,
                informe,
                segunda_pasada=segunda,
                segunda_pasada_fallida=segunda_fallida,
            )

            extraccion = models.Extraction(
                invoice_id=factura_db.id,
                origen="vlm",
                modelo=resultado.modelo,
                intentos=resultado.intentos,
                respuestas_crudas=resultado.respuestas_crudas,
                factura=resultado.factura.model_dump(mode="json"),
                validacion=informe.model_dump(mode="json"),
                confianza=conf.model_dump(mode="json"),
            )
            sesion.add(extraccion)
            estado = (
                models.AUTO_APPROVED
                if conf.decision == "auto_approve"
                else models.NEEDS_REVIEW
            )
            factura_db.status = estado
            factura_db.error = None
            sesion.commit()

            notificar_webhook(
                {
                    "invoice_id": factura_db.id,
                    "estado": estado,
                    "confianza_global": conf.global_score,
                    "factura": extraccion.factura,
                }
            )
            return estado

        except Exception as excepcion:  # noqa: BLE001 - el job registra cualquier fallo
            logger.exception("Fallo procesando la factura %s", invoice_id)
            # Si lo que falló fue el commit de la extracción, la sesión queda
            # inservible (y con la extracción pendiente): sin el rollback, el
            # commit del estado volvería a fallar y la factura se quedaría en
            # "processing" para siempre.
            sesion.rollback()
            factura_db.status = models.FAILED
            factura_db.error = error_para_guardar(excepcion)
            sesion.commit()
            notificar_webhook(
                {"invoice_id": factura_db.id, "estado": models.FAILED, "error": factura_db.error}
            )
            return models.FAILED
