"""UI Gradio de revisión humana.

Muestra la cola de facturas en ``needs_review``, la imagen del documento junto
al JSON extraído editable, y botones para aprobar o corregir (ambos llaman a
la API, que registra el diff campo a campo en ``corrections``).

Arranque: ``docustruct-review`` (o ``python -m docustruct.review.app``).
Requiere el extra ``[ui]`` (``pip install 'docustruct[ui]'``) y la API en
marcha (``DS_API_URL``; con ``DS_API_TOKEN`` si la API exige token).
"""

import importlib.util
import json
import os
import sys
from pathlib import Path

import httpx

from docustruct.config import get_settings


def _api() -> httpx.Client:
    ajustes = get_settings()
    cabeceras = {}
    if ajustes.api_token is not None:
        cabeceras["Authorization"] = f"Bearer {ajustes.api_token.get_secret_value()}"
    return httpx.Client(base_url=ajustes.api_url.rstrip("/"), timeout=30.0, headers=cabeceras)


def listar_pendientes() -> list[list[str]]:
    """Filas [id, fichero, confianza global] de la cola de revisión."""
    with _api() as api:
        respuesta = api.get("/invoices", params={"estado": "needs_review", "limit": 100})
        respuesta.raise_for_status()
        filas = []
        for item in respuesta.json()["items"]:
            detalle = api.get(f"/invoices/{item['id']}").json()
            confianza = (detalle.get("extraccion") or {}).get("confianza") or {}
            filas.append([item["id"], item["filename"], str(confianza.get("global_score", "-"))])
        return filas


def cargar_factura(invoice_id: str):
    """Devuelve (imagen 1.ª página, JSON editable, resumen de validación)."""
    invoice_id = (invoice_id or "").strip()
    if not invoice_id:
        return None, "", "Introduce un id de factura"
    with _api() as api:
        detalle = api.get(f"/invoices/{invoice_id}")
        if detalle.status_code == 404:
            return None, "", "Factura no encontrada"
        detalle.raise_for_status()
        datos = detalle.json()

        imagen = None
        fichero = api.get(f"/invoices/{invoice_id}/file")
        if fichero.status_code == 200:
            from docustruct.preprocess import documento_a_imagenes  # import tardío

            paginas = documento_a_imagenes(fichero.content, datos["filename"])
            imagen = paginas[0] if paginas else None

    extraccion = datos.get("extraccion") or {}
    factura_json = json.dumps(extraccion.get("factura") or {}, indent=2, ensure_ascii=False)
    validacion = extraccion.get("validacion") or {}
    resumen = (
        f"Estado: {datos['estado']} | score reglas: {validacion.get('score', '-')} | "
        f"errores: {len(validacion.get('errores', []))} | "
        f"warnings: {len(validacion.get('warnings', []))}"
    )
    return imagen, factura_json, resumen


def _enviar_revision(invoice_id: str, cuerpo: dict) -> str:
    with _api() as api:
        respuesta = api.post(f"/invoices/{invoice_id.strip()}/review", json=cuerpo)
        if respuesta.status_code >= 400:
            return f"Error {respuesta.status_code}: {respuesta.text}"
        datos = respuesta.json()
        return f"OK: estado {datos['estado']} ({datos['correcciones']} correcciones registradas)"


def aprobar(invoice_id: str) -> str:
    """Aprueba la extracción tal cual (sin correcciones)."""
    return _enviar_revision(invoice_id, {"aprobar": True})


def corregir(invoice_id: str, factura_json: str) -> str:
    """Envía la factura editada; la API calcula y guarda el diff."""
    try:
        factura = json.loads(factura_json)
    except json.JSONDecodeError as excepcion:
        return f"JSON no válido: {excepcion}"
    return _enviar_revision(invoice_id, {"factura": factura})


def resumen_libro_contable(moneda: str = "") -> tuple[str, list[list[str]]]:
    """Consulta GET /exports/accounting y devuelve (resumen por moneda, filas)."""
    params: dict[str, str | int] = {"limit": 100}
    if moneda and moneda.strip():
        params["moneda"] = moneda.strip().upper()
    with _api() as api:
        respuesta = api.get("/exports/accounting", params=params)
        respuesta.raise_for_status()
        datos = respuesta.json()

    totales = datos.get("totales_por_moneda") or {}
    if totales:
        partes = [
            f"**{cod}**: base `{t['base_imponible']}` · IVA `{t['cuota_iva']}`"
            f" · total **`{t['total']}`**"
            for cod, t in sorted(totales.items())
        ]
        resumen_md = f"Facturas contabilizadas: **{datos.get('total', 0)}** — " + " | ".join(partes)
    else:
        resumen_md = "Sin facturas aprobadas para el filtro indicado."

    filas = [
        [
            str(it.get("invoice_id", "")),
            str(it.get("numero_factura", "")),
            str(it.get("fecha_emision", "")),
            str(it.get("emisor_nif", "")),
            str(it.get("base_imponible", "")),
            str(it.get("cuota_iva", "")),
            str(it.get("total", "")),
            str(it.get("moneda", "")),
            str(it.get("estado", "")),
        ]
        for it in datos.get("items", [])
    ]
    return resumen_md, filas


def exportar_csv_contable(moneda: str = "") -> str:
    """Descarga el libro registro contable en formato CSV desde GET /exports/accounting."""
    params: dict[str, str | int] = {"formato": "csv", "limit": 1000}
    if moneda and moneda.strip():
        params["moneda"] = moneda.strip().upper()
    with _api() as api:
        respuesta = api.get("/exports/accounting", params=params)
        respuesta.raise_for_status()
        return respuesta.text


def construir_demo():
    """Construye la interfaz Gradio (import perezoso del extra [ui])."""
    try:
        import gradio as gr  # noqa: PLC0415 - import perezoso intencionado
    except ImportError as excepcion:  # pragma: no cover - depende del extra [ui]
        raise ImportError(
            "gradio no está instalado. Instala el extra: pip install 'docustruct[ui]'"
        ) from excepcion

    with gr.Blocks(title="DocuStruct — Revisión humana") as demo:
        gr.Markdown("# DocuStruct — Cola de revisión humana")
        with gr.Row():
            boton_refrescar = gr.Button("Refrescar pendientes")
        tabla = gr.Dataframe(
            headers=["id", "fichero", "confianza"], interactive=False, label="Pendientes"
        )
        with gr.Row():
            campo_id = gr.Textbox(label="Id de factura", placeholder="pega aquí el id")
            boton_cargar = gr.Button("Cargar")
        resumen = gr.Markdown()
        with gr.Row():
            imagen = gr.Image(label="Documento", type="pil")
            editor = gr.Code(label="Factura extraída (editable)", language="json")
        with gr.Row():
            boton_aprobar = gr.Button("Aprobar tal cual", variant="secondary")
            boton_corregir = gr.Button("Guardar corrección", variant="primary")
        estado = gr.Markdown()

        with gr.Accordion("Libro registro contable (exportación JSON / CSV)", open=False):
            with gr.Row():
                filtro_moneda = gr.Textbox(
                    label="Filtrar por moneda ISO-4217 (opcional)", placeholder="EUR"
                )
                boton_libro = gr.Button("Consultar libro contable")
                boton_csv = gr.Button("Generar CSV")
            resumen_contable = gr.Markdown()
            tabla_contable = gr.Dataframe(
                headers=[
                    "invoice_id",
                    "numero_factura",
                    "fecha_emision",
                    "emisor_nif",
                    "base_imponible",
                    "cuota_iva",
                    "total",
                    "moneda",
                    "estado",
                ],
                interactive=False,
                label="Facturas aprobadas",
            )
            csv_contable = gr.Code(label="CSV exportado", language=None)

        boton_refrescar.click(listar_pendientes, outputs=tabla)
        boton_cargar.click(cargar_factura, inputs=campo_id, outputs=[imagen, editor, resumen])
        boton_aprobar.click(aprobar, inputs=campo_id, outputs=estado)
        boton_corregir.click(corregir, inputs=[campo_id, editor], outputs=estado)
        boton_libro.click(
            resumen_libro_contable,
            inputs=filtro_moneda,
            outputs=[resumen_contable, tabla_contable],
        )
        boton_csv.click(exportar_csv_contable, inputs=filtro_moneda, outputs=csv_contable)
    return demo


#: Entorno de la imagen Docker con gradio. El de la API (/opt/venv, el primero del
#: PATH) no lo incluye porque gradio exige pillow<13 (ver Dockerfile).
PYTHON_UI = Path("/opt/venv-ui/bin/python")


def _python_con_gradio() -> Path | None:
    """Intérprete al que saltar si este no tiene gradio y existe el entorno de la UI."""
    if importlib.util.find_spec("gradio") is not None:
        return None
    if PYTHON_UI.exists() and Path(sys.executable) != PYTHON_UI:
        return PYTHON_UI
    return None


def main() -> None:
    """Lanza la UI en el puerto 7861."""
    # `python -m docustruct.review.app` (compose.yaml) arranca con el Python de la
    # API: se relanza en el de la UI, sin exigir cambios en el compose del VPS.
    python_ui = _python_con_gradio()
    if python_ui is not None:
        os.execv(python_ui, [str(python_ui), "-m", "docustruct.review.app"])
    construir_demo().launch(server_name="0.0.0.0", server_port=7861)


if __name__ == "__main__":
    main()
