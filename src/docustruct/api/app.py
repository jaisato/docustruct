"""API HTTP de DocuStruct.

Endpoints:

* ``POST /invoices``: sube un PDF/imagen, guarda el original y encola el job.
* ``GET /invoices``: lista con filtro por estado y paginación.
* ``GET /invoices/{id}``: estado + última extracción (factura, validación, confianza).
* ``GET /invoices/{id}/file``: bytes del documento original (para la UI de revisión).
* ``POST /invoices/{id}/review``: aprobación o corrección humana; guarda el
  diff campo a campo en ``corrections`` (dataset del data flywheel).
* ``GET /health``: sonda de vida.
"""

from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from docustruct import __version__
from docustruct.api.diff import diferencias
from docustruct.db import base as db_base
from docustruct.db import models
from docustruct.extract import confidence
from docustruct.intake import queue as cola
from docustruct.intake import storage
from docustruct.schemas.factura import SCHEMA_VERSION, FacturaExtraida
from docustruct.validate import rules

_TIPOS_ADMITIDOS = {
    "application/pdf": ".pdf",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/tiff": ".tif",
}


class RevisionEntrada(BaseModel):
    """Cuerpo de la revisión humana: factura corregida completa y/o aprobación."""

    factura: dict | None = Field(
        default=None, description="Factura corregida completa (JSON del esquema)"
    )
    aprobar: bool = Field(default=False, description="Aprobar sin cambios")
    notas: str | None = None


def get_db():
    """Dependencia FastAPI: sesión de base de datos por petición."""
    with db_base.crear_sesion() as sesion:
        yield sesion


SesionBD = Annotated[Session, Depends(get_db)]


@asynccontextmanager
async def _ciclo_vida(app: FastAPI):
    db_base.init_db()
    yield


def _resumen(factura_db: models.Invoice) -> dict:
    return {
        "id": factura_db.id,
        "filename": factura_db.filename,
        "estado": factura_db.status,
        "creada": factura_db.created_at.isoformat(),
        "actualizada": factura_db.updated_at.isoformat(),
    }


def _ultima_extraccion(factura_db: models.Invoice) -> models.Extraction | None:
    return factura_db.extractions[-1] if factura_db.extractions else None


def create_app() -> FastAPI:
    """Construye la aplicación FastAPI (factoría para tests y ASGI)."""
    app = FastAPI(
        title="DocuStruct API",
        version=__version__,
        description="Extracción estructurada de facturas españolas con VLM local",
        lifespan=_ciclo_vida,
    )

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "version": __version__, "schema_version": SCHEMA_VERSION}

    @app.post("/invoices", status_code=201)
    async def subir_factura(file: UploadFile, sesion: SesionBD) -> dict:
        tipo = file.content_type or ""
        try:
            nombre = storage.normalizar_nombre(file.filename or "documento")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if tipo not in _TIPOS_ADMITIDOS and not nombre.lower().endswith(
            (".pdf", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff")
        ):
            raise HTTPException(415, f"Tipo de documento no soportado: {tipo or nombre}")

        datos = await file.read()
        if not datos:
            raise HTTPException(400, "Fichero vacío")

        factura_db = models.Invoice(filename=nombre, content_type=tipo or "application/pdf")
        sesion.add(factura_db)
        sesion.commit()

        factura_db.storage_key = storage.guardar_original(factura_db.id, nombre, datos)
        sesion.commit()

        trabajo = cola.encolar_procesamiento(factura_db.id)
        sesion.refresh(factura_db)
        return {**_resumen(factura_db), "job": trabajo}

    @app.get("/invoices")
    def listar_facturas(
        sesion: SesionBD,
        estado: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        consulta = select(models.Invoice).order_by(models.Invoice.created_at.desc())
        contador = select(func.count()).select_from(models.Invoice)
        if estado:
            if estado not in models.ESTADOS:
                raise HTTPException(422, f"Estado desconocido: {estado}")
            consulta = consulta.where(models.Invoice.status == estado)
            contador = contador.where(models.Invoice.status == estado)
        filas = sesion.scalars(consulta.limit(limit).offset(offset)).all()
        total = sesion.scalar(contador) or 0
        return {"total": total, "items": [_resumen(fila) for fila in filas]}

    @app.get("/invoices/{invoice_id}")
    def detalle_factura(invoice_id: str, sesion: SesionBD) -> dict:
        factura_db = sesion.get(models.Invoice, invoice_id)
        if factura_db is None:
            raise HTTPException(404, "Factura no encontrada")
        extraccion = _ultima_extraccion(factura_db)
        detalle = {**_resumen(factura_db), "error": factura_db.error, "extraccion": None}
        if extraccion is not None:
            detalle["extraccion"] = {
                "origen": extraccion.origen,
                "modelo": extraccion.modelo,
                "intentos": extraccion.intentos,
                "factura": extraccion.factura,
                "validacion": extraccion.validacion,
                "confianza": extraccion.confianza,
            }
        return detalle

    @app.get("/invoices/{invoice_id}/file")
    def fichero_original(invoice_id: str, sesion: SesionBD) -> Response:
        factura_db = sesion.get(models.Invoice, invoice_id)
        if factura_db is None or not factura_db.storage_key:
            raise HTTPException(404, "Original no disponible")
        datos = storage.leer_original(factura_db.storage_key)
        return Response(content=datos, media_type=factura_db.content_type)

    @app.post("/invoices/{invoice_id}/review")
    def revisar_factura(
        invoice_id: str, cuerpo: RevisionEntrada, sesion: SesionBD
    ) -> dict:
        factura_db = sesion.get(models.Invoice, invoice_id)
        if factura_db is None:
            raise HTTPException(404, "Factura no encontrada")
        extraccion = _ultima_extraccion(factura_db)
        if extraccion is None or extraccion.factura is None:
            raise HTTPException(409, "La factura aún no tiene extracción que revisar")

        if cuerpo.factura is None:
            if not cuerpo.aprobar:
                raise HTTPException(422, "Indica 'aprobar' o envía la factura corregida")
            factura_db.status = models.APPROVED
            sesion.commit()
            return {**_resumen(factura_db), "correcciones": 0}

        try:
            corregida = FacturaExtraida.model_validate(cuerpo.factura)
        except Exception as excepcion:
            raise HTTPException(422, f"Factura corregida no válida: {excepcion}") from excepcion

        nueva = corregida.model_dump(mode="json")
        cambios = diferencias(extraccion.factura, nueva)
        for campo, viejo, nuevo in cambios:
            sesion.add(
                models.Correction(
                    invoice_id=factura_db.id,
                    extraction_id=extraccion.id,
                    campo=campo,
                    valor_anterior=viejo,
                    valor_nuevo=nuevo,
                )
            )

        informe = rules.evaluar(corregida)
        conf = confidence.puntuar(corregida, informe)
        sesion.add(
            models.Extraction(
                invoice_id=factura_db.id,
                origen="revision_humana",
                modelo=None,
                intentos=1,
                factura=nueva,
                validacion=informe.model_dump(mode="json"),
                confianza=conf.model_dump(mode="json"),
            )
        )
        factura_db.status = models.CORRECTED if cambios else models.APPROVED
        sesion.commit()
        return {**_resumen(factura_db), "correcciones": len(cambios)}

    return app


app = create_app()
