"""Render de una factura sintética a PDF con fpdf2 (layout limpio de factura).

TODO(jairo): variante "bonita" con plantillas HTML + weasyprint para ampliar
la diversidad visual del dataset sintético (extensión documentada en README).
"""

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - solo para tipado
    from docustruct.schemas.factura import FacturaExtraida


def _latin1(texto: str | None) -> str:
    """fpdf2 con fuentes core usa latin-1: sustituimos lo no representable."""
    return (texto or "").encode("latin-1", "replace").decode("latin-1")


def factura_a_pdf(factura: "FacturaExtraida", ruta: Path) -> Path:
    """Dibuja la factura en un PDF A4 y lo escribe en ``ruta``."""
    from fpdf import FPDF  # import perezoso

    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    # Cabecera
    pdf.set_font("helvetica", "B", 20)
    pdf.cell(0, 12, "FACTURA", align="R")
    pdf.ln(14)

    pdf.set_font("helvetica", "", 10)
    pdf.cell(95, 6, _latin1(f"Nº de factura: {factura.numero_factura}"))
    fecha = factura.fecha_emision.isoformat() if factura.fecha_emision else "-"
    pdf.cell(0, 6, _latin1(f"Fecha de emisión: {fecha}"), align="R")
    pdf.ln(6)
    if factura.fecha_vencimiento:
        pdf.cell(95, 6, "")
        pdf.cell(0, 6, _latin1(f"Vencimiento: {factura.fecha_vencimiento.isoformat()}"), align="R")
        pdf.ln(6)
    pdf.ln(4)

    # Emisor / receptor
    pdf.set_font("helvetica", "B", 11)
    pdf.cell(95, 6, "Emisor")
    pdf.cell(0, 6, "Cliente")
    pdf.ln(6)
    pdf.set_font("helvetica", "", 9)
    y_bloques = pdf.get_y()
    pdf.multi_cell(
        90,
        5,
        _latin1(
            f"{factura.emisor.nombre}\nNIF: {factura.emisor.nif or '-'}\n"
            f"{factura.emisor.direccion or ''}"
        ),
    )
    y_fin_emisor = pdf.get_y()
    pdf.set_xy(105, y_bloques)
    pdf.multi_cell(
        90,
        5,
        _latin1(
            f"{factura.receptor.nombre}\nNIF: {factura.receptor.nif or '-'}\n"
            f"{factura.receptor.direccion or ''}"
        ),
    )
    pdf.set_y(max(y_fin_emisor, pdf.get_y()) + 6)

    # Tabla de líneas
    anchos = (88, 18, 28, 18, 38)
    pdf.set_font("helvetica", "B", 9)
    pdf.set_fill_color(235, 235, 235)
    for titulo, ancho in zip(
        ("Descripción", "Cant.", "Precio ud.", "IVA %", "Importe (EUR)"), anchos, strict=True
    ):
        pdf.cell(ancho, 7, _latin1(titulo), border=1, fill=True, align="C")
    pdf.ln(7)
    pdf.set_font("helvetica", "", 9)
    for linea in factura.lineas:
        pdf.cell(anchos[0], 7, _latin1(linea.descripcion[:52]), border=1)
        pdf.cell(anchos[1], 7, str(linea.cantidad), border=1, align="R")
        pdf.cell(anchos[2], 7, f"{linea.precio_unitario:.2f}", border=1, align="R")
        pdf.cell(anchos[3], 7, f"{linea.tipo_iva:.0f}", border=1, align="R")
        pdf.cell(anchos[4], 7, f"{linea.importe:.2f}", border=1, align="R")
        pdf.ln(7)
    pdf.ln(4)

    # Desglose de IVA
    pdf.set_font("helvetica", "B", 9)
    for titulo in ("Base imponible", "Tipo IVA", "Cuota IVA"):
        pdf.cell(40, 7, titulo, border=1, fill=True, align="C")
    con_recargo = any(desglose.tipo_recargo is not None for desglose in factura.desglose_iva)
    if con_recargo:
        pdf.cell(30, 7, "Rec. eq. %", border=1, fill=True, align="C")
        pdf.cell(30, 7, "Cuota rec.", border=1, fill=True, align="C")
    pdf.ln(7)
    pdf.set_font("helvetica", "", 9)
    for desglose in factura.desglose_iva:
        pdf.cell(40, 7, f"{desglose.base:.2f}", border=1, align="R")
        pdf.cell(40, 7, f"{desglose.tipo_iva:.0f} %", border=1, align="R")
        pdf.cell(40, 7, f"{desglose.cuota:.2f}", border=1, align="R")
        if con_recargo:
            recargo = f"{desglose.tipo_recargo:.1f}" if desglose.tipo_recargo is not None else "-"
            cuota_recargo = (
                f"{desglose.cuota_recargo:.2f}" if desglose.cuota_recargo is not None else "-"
            )
            pdf.cell(30, 7, recargo, border=1, align="R")
            pdf.cell(30, 7, cuota_recargo, border=1, align="R")
        pdf.ln(7)

    # Total
    pdf.ln(4)
    pdf.set_font("helvetica", "B", 12)
    pdf.cell(120, 9, "")
    pdf.cell(70, 9, _latin1(f"TOTAL: {factura.total:.2f} EUR"), border=1, align="C")
    pdf.ln(12)

    if factura.observaciones:
        pdf.set_font("helvetica", "I", 8)
        pdf.multi_cell(0, 4, _latin1(factura.observaciones))

    ruta.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(ruta))
    return ruta
