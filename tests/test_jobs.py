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


def test_si_falla_la_segunda_pasada_la_factura_queda_en_revision(monkeypatch, factura_valida):
    """Con self-consistency, una segunda pasada fallida dejaba la factura en failed y se
    perdía la primera extracción, ya validada. Sin acuerdo, va a revisión."""
    from docustruct.config import get_settings
    from docustruct.extract.vlm import ErrorExtraccion

    monkeypatch.setenv("DS_SELF_CONSISTENCY", "true")
    get_settings.cache_clear()
    llamadas = []

    class ClienteVLMFalso:
        def __init__(self, *args, **kwargs):
            pass

        def extraer(self, imagenes_b64):
            llamadas.append(len(llamadas) + 1)
            if len(llamadas) == 2:
                raise ErrorExtraccion("Extracción fallida tras 3 intentos: JSON no válido")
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

    assert jobs.procesar_factura(invoice_id) == models.NEEDS_REVIEW
    assert llamadas == [1, 2]
    with db_base.crear_sesion() as sesion:
        factura_db = sesion.get(models.Invoice, invoice_id)
        assert factura_db.status == models.NEEDS_REVIEW
        assert factura_db.error is None
        (extraccion,) = factura_db.extractions
        assert extraccion.factura == factura_valida.model_dump(mode="json")
        acuerdos = [campo["acuerdo"] for campo in extraccion.confianza["por_campo"].values()]
        assert acuerdos and all(acuerdo == 0.0 for acuerdo in acuerdos)
