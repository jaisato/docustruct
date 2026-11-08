"""Worker de RQ de DocuStruct: ninguna factura se queda en ``processing``.

``rq worker --worker-class docustruct.intake.worker.WorkerDocuStruct docustruct``
(el servicio ``worker`` del compose). Es el ``Worker`` de RQ con un único
cambio: cuando el proceso hijo que ejecuta un job (work horse) muere sin
terminarlo (OOM, SIGKILL), RQ mueve el job a la cola de fallidos pero no ejecuta
ningún código del job, ni sus callbacks ``on_failure``. Aquí se marca la
factura como fallida (``jobs.marcar_interrumpida``) para que la API y el
webhook lo reflejen.
"""

import logging

from rq import Worker

from docustruct.intake import jobs

logger = logging.getLogger(__name__)


class WorkerDocuStruct(Worker):
    """``rq.Worker`` que da por fallida la factura de un work horse muerto."""

    def handle_work_horse_killed(self, job, retpid, ret_val, rusage):
        super().handle_work_horse_killed(job, retpid, ret_val, rusage)
        if job.func_name != jobs.NOMBRE_JOB or not job.args:
            return
        try:
            jobs.marcar_interrumpida(str(job.args[0]))
        except Exception:  # noqa: BLE001 - el worker no debe caer por esto
            logger.exception("No se pudo marcar como fallida la factura del job %s", job.id)
