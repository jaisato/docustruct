"""Modelos ORM: ``invoices``, ``extractions`` y ``corrections``.

La tabla ``corrections`` es la pieza del *data flywheel* (ADR-0003): cada
corrección humana guarda el diff campo a campo y alimenta el dataset de
fine-tuning LoRA del VLM.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from docustruct.db.base import Base

# Estados del ciclo de vida de una factura.
RECEIVED = "received"
PROCESSING = "processing"
AUTO_APPROVED = "auto_approved"
NEEDS_REVIEW = "needs_review"
CORRECTED = "corrected"
APPROVED = "approved"
FAILED = "failed"
ESTADOS = (RECEIVED, PROCESSING, AUTO_APPROVED, NEEDS_REVIEW, CORRECTED, APPROVED, FAILED)


def nuevo_id() -> str:
    """Id de una fila nueva. La API lo asigna a la factura antes de guardarla, porque la
    clave del original lo lleva y el original se guarda primero."""
    return uuid.uuid4().hex


def _ahora() -> datetime:
    return datetime.now(UTC)


class Invoice(Base):
    """Documento recibido y su estado en el pipeline."""

    __tablename__ = "invoices"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=nuevo_id)
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(100))
    storage_key: Mapped[str | None] = mapped_column(String(512), default=None)
    status: Mapped[str] = mapped_column(String(32), default=RECEIVED, index=True)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_ahora)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_ahora, onupdate=_ahora
    )

    extractions: Mapped[list["Extraction"]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan", order_by="Extraction.created_at"
    )
    corrections: Mapped[list["Correction"]] = relationship(
        back_populates="invoice", cascade="all, delete-orphan"
    )


class Extraction(Base):
    """Una extracción (del VLM o resultante de una revisión humana)."""

    __tablename__ = "extractions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=nuevo_id)
    invoice_id: Mapped[str] = mapped_column(ForeignKey("invoices.id"), index=True)
    origen: Mapped[str] = mapped_column(String(32), default="vlm")  # vlm | revision_humana
    modelo: Mapped[str | None] = mapped_column(String(100), default=None)
    intentos: Mapped[int] = mapped_column(default=1)
    respuestas_crudas: Mapped[list | None] = mapped_column(JSON, default=None)
    factura: Mapped[dict | None] = mapped_column(JSON, default=None)
    validacion: Mapped[dict | None] = mapped_column(JSON, default=None)
    confianza: Mapped[dict | None] = mapped_column(JSON, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_ahora)

    invoice: Mapped[Invoice] = relationship(back_populates="extractions")


class Correction(Base):
    """Diff campo a campo de una corrección humana (dataset de mejora continua)."""

    __tablename__ = "corrections"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=nuevo_id)
    invoice_id: Mapped[str] = mapped_column(ForeignKey("invoices.id"), index=True)
    extraction_id: Mapped[str | None] = mapped_column(
        ForeignKey("extractions.id"), default=None
    )
    campo: Mapped[str] = mapped_column(String(255))
    valor_anterior: Mapped[str | None] = mapped_column(Text, default=None)
    valor_nuevo: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_ahora)

    invoice: Mapped[Invoice] = relationship(back_populates="corrections")
