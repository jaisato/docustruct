"""Tests del job de procesamiento ante fallos de la base de datos."""

import copy

from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from docustruct.db import base as db_base
from docustruct.db import models
from docustruct.extract.vlm import ResultadoVLM
from docustruct.intake import jobs, storage


def test_fallo_al_guardar_la_extraccion_marca_failed(monkeypatch, factura_valida):
    """Si el commit de la extracción falla, la sesión se recupera y la factura queda failed."""

    class ClienteVLMFalso:
        def __init__(self, *args, **kwargs):
            pass

        def extraer(self, imagenes_b64):
            return ResultadoVLM(
                factura=copy.deepcopy(factura_valida),
                respuestas_crudas=["{}"],
                intentos=1,
                modelo="vlm-falso",
            )

    monkeypatch.setattr(jobs, "ClienteVLM", ClienteVLMFalso)
    monkeypatch.setattr(jobs, "documento_a_imagenes", lambda datos, nombre: [])

    db_base.init_db()
    with db_base.crear_sesion() as sesion:
        factura_db = models.Invoice(filename="f.pdf", content_type="application/pdf")
        sesion.add(factura_db)
        sesion.commit()
        factura_db.storage_key = storage.guardar_original(factura_db.id, "f.pdf", b"%PDF-")
        sesion.commit()
        invoice_id = factura_db.id

    def fallar_con_extraccion(sesion, contexto, instancias):
        if any(isinstance(objeto, models.Extraction) for objeto in sesion.new):
            raise OperationalError("INSERT", {}, Exception("BD caída"))

    event.listen(Session, "before_flush", fallar_con_extraccion)
    try:
        assert jobs.procesar_factura(invoice_id) == models.FAILED
    finally:
        event.remove(Session, "before_flush", fallar_con_extraccion)

    with db_base.crear_sesion() as sesion:
        factura_db = sesion.get(models.Invoice, invoice_id)
        assert factura_db.status == models.FAILED
        assert "BD caída" in factura_db.error
        assert factura_db.extractions == []
