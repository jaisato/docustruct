"""Un work horse de RQ que muere no deja la factura en ``processing`` para siempre.

Cuando el proceso hijo que ejecuta el job muere (OOM con un PDF enorme, SIGKILL),
RQ mueve el job a fallidos sin ejecutar nada del job: ni el ``except`` de
``procesar_factura`` ni los callbacks ``on_failure``.
"""

from types import SimpleNamespace

import pytest
from rq.utils import import_attribute

from docustruct.db import base as db_base
from docustruct.db import models
from docustruct.intake import jobs
from docustruct.intake.worker import WorkerDocuStruct


def _factura(estado: str) -> str:
    db_base.init_db()
    with db_base.crear_sesion() as sesion:
        factura_db = models.Invoice(filename="f.pdf", content_type="application/pdf", status=estado)
        sesion.add(factura_db)
        sesion.commit()
        return factura_db.id


def _estado(invoice_id: str) -> tuple[str, str | None]:
    with db_base.crear_sesion() as sesion:
        factura_db = sesion.get(models.Invoice, invoice_id)
        return factura_db.status, factura_db.error


def _worker() -> WorkerDocuStruct:
    """Sin conexión a Redis: el hook no la usa (el padre solo registra el aviso)."""
    worker = object.__new__(WorkerDocuStruct)
    worker._work_horse_killed_handler = None
    worker.log = SimpleNamespace(warning=lambda *a, **k: None)
    return worker


def test_el_nombre_del_job_es_el_que_encola_la_api():
    assert import_attribute(jobs.NOMBRE_JOB) is jobs.procesar_factura


@pytest.mark.parametrize("estado", [models.PROCESSING, models.RECEIVED])
def test_un_work_horse_muerto_marca_la_factura_como_fallida(monkeypatch, estado):
    enviados: list[dict] = []
    monkeypatch.setattr(jobs, "notificar_webhook", enviados.append)
    invoice_id = _factura(estado)
    job = SimpleNamespace(id="job-1", func_name=jobs.NOMBRE_JOB, args=(invoice_id,))

    _worker().handle_work_horse_killed(job, retpid=123, ret_val=9, rusage=None)

    assert _estado(invoice_id) == (models.FAILED, jobs.MOTIVO_PROCESO_TERMINADO)
    assert enviados == [
        {"invoice_id": invoice_id, "estado": models.FAILED, "error": jobs.MOTIVO_PROCESO_TERMINADO}
    ]


def test_no_toca_facturas_ya_terminadas_ni_jobs_ajenos(monkeypatch):
    monkeypatch.setattr(jobs, "notificar_webhook", lambda carga: None)
    aprobada = _factura(models.AUTO_APPROVED)
    en_curso = _factura(models.PROCESSING)
    worker = _worker()
    worker.handle_work_horse_killed(
        SimpleNamespace(id="j", func_name=jobs.NOMBRE_JOB, args=(aprobada,)), 1, 9, None
    )
    worker.handle_work_horse_killed(
        SimpleNamespace(id="j", func_name="otro.modulo.tarea", args=(en_curso,)), 1, 9, None
    )
    assert _estado(aprobada)[0] == models.AUTO_APPROVED
    assert _estado(en_curso)[0] == models.PROCESSING
    assert jobs.marcar_interrumpida("no-existe") is False


def test_el_hook_no_deja_conexiones_abiertas_en_el_proceso_padre(monkeypatch):
    """RQ saca cada work horse por fork del proceso que ejecuta el hook.

    Un motor cacheado ahí lo heredaban todos los jobs posteriores con su conexión
    abierta: al reiniciarse PostgreSQL, cada job fallaba al usarla (el padre nunca
    la renovaba) y las facturas se quedaban en ``received``.
    """
    monkeypatch.setattr(jobs, "notificar_webhook", lambda carga: None)
    invoice_id = _factura(models.PROCESSING)
    job = SimpleNamespace(id="job-1", func_name=jobs.NOMBRE_JOB, args=(invoice_id,))

    _worker().handle_work_horse_killed(job, retpid=123, ret_val=9, rusage=None)

    assert db_base._motores == {}
    assert _estado(invoice_id)[0] == models.FAILED


def test_tampoco_las_deja_si_marcar_falla(monkeypatch):
    def falla_con_el_motor_abierto(invoice_id):
        db_base.init_db()
        raise RuntimeError("BD caída a medias")

    monkeypatch.setattr(jobs, "marcar_interrumpida", falla_con_el_motor_abierto)
    job = SimpleNamespace(id="j", func_name=jobs.NOMBRE_JOB, args=("x",))
    _worker().handle_work_horse_killed(job, 1, 9, None)
    assert db_base._motores == {}


def test_un_fallo_al_marcar_no_tumba_el_worker(monkeypatch):
    def bd_caida(invoice_id):
        raise RuntimeError("BD caída")

    monkeypatch.setattr(jobs, "marcar_interrumpida", bd_caida)
    job = SimpleNamespace(id="j", func_name=jobs.NOMBRE_JOB, args=("x",))
    _worker().handle_work_horse_killed(job, 1, 9, None)  # no lanza
