"""Demo pública de DocuStruct para Hugging Face Spaces (Gradio, CPU).

Modos de funcionamiento:

* **Ejemplos precargados** (siempre): renderiza los PDF sintéticos del golden
  set y muestra su JSON ground-truth.
* **Extracción en vivo** (opcional): si el Space define ``DS_API_URL`` (y
  opcionalmente ``DS_API_TOKEN``) apuntando a una API DocuStruct desplegada,
  los ficheros subidos se envían a ``POST /invoices`` y se consulta el
  resultado. El Space no ejecuta ningún VLM localmente.
"""

import json
import os
import threading
import time
from pathlib import Path

import gradio as gr
import httpx

API_URL = os.environ.get("DS_API_URL", "").rstrip("/")
DIR_EJEMPLOS = Path(__file__).parent / "ejemplos"
#: Gradio atiende cada evento en un hilo y PDFium no admite llamadas simultáneas
#: desde varios hilos (ni sobre documentos distintos): el render va en serie, como
#: en ``docustruct.preprocess.pdf``, que el Space no importa.
_CANDADO_PDFIUM = threading.Lock()


def _render_pdf(ruta: Path):
    import pypdfium2 as pdfium

    with _CANDADO_PDFIUM:
        documento = pdfium.PdfDocument(str(ruta))
        try:
            # convert("RGB") copia el bitmap: fuera del candado ya no se toca PDFium.
            imagen = documento[0].render(scale=2.0).to_pil().convert("RGB")
        finally:
            documento.close()
    imagen.thumbnail((1280, 1280))
    return imagen


def listar_ejemplos() -> list[str]:
    return sorted(p.name for p in DIR_EJEMPLOS.glob("*.pdf"))


def cargar_ejemplo(nombre: str):
    if not nombre:
        return None, "Selecciona un ejemplo"
    ruta_pdf = DIR_EJEMPLOS / nombre
    ruta_json = ruta_pdf.with_suffix(".json")
    gold = ruta_json.read_text(encoding="utf-8") if ruta_json.exists() else "{}"
    return _render_pdf(ruta_pdf), gold


def extraer_en_vivo(fichero):
    if not API_URL:
        return (
            "La extracción en vivo está desactivada en esta demo.\n"
            "Configura DS_API_URL en los Secrets del Space apuntando a una API "
            "DocuStruct (ver README del repositorio)."
        )
    if fichero is None:
        return "Sube un PDF o imagen primero."
    cabeceras = {}
    token = os.environ.get("DS_API_TOKEN")
    if token:
        cabeceras["Authorization"] = f"Bearer {token}"
    ruta = Path(fichero)
    with httpx.Client(base_url=API_URL, timeout=180.0, headers=cabeceras) as api:
        with ruta.open("rb") as contenido:
            respuesta = api.post(
                "/invoices",
                files={"file": (ruta.name, contenido, "application/pdf")},
            )
        if respuesta.status_code >= 400:
            return f"Error {respuesta.status_code}: {respuesta.text}"
        invoice_id = respuesta.json()["id"]
        for _ in range(60):  # hasta ~3 min de polling
            detalle = api.get(f"/invoices/{invoice_id}").json()
            if detalle["estado"] not in ("received", "processing"):
                return json.dumps(detalle, indent=2, ensure_ascii=False)
            time.sleep(3)
    return "Tiempo de espera agotado; consulta la API más tarde."


with gr.Blocks(title="DocuStruct — demo") as demo:
    gr.Markdown(
        "# DocuStruct — extracción estructurada de facturas españolas\n"
        "VLM local + validación determinista (NIF, cuadre de IVA) + revisión humana. "
        "[Repositorio](https://github.com/jaisato/docustruct)"
    )
    with gr.Tab("Ejemplos del golden set"):
        selector = gr.Dropdown(choices=listar_ejemplos(), label="Factura sintética")
        boton = gr.Button("Cargar")
        with gr.Row():
            imagen = gr.Image(label="Documento", type="pil")
            gold = gr.Code(label="Ground truth (JSON)", language="json")
        boton.click(cargar_ejemplo, inputs=selector, outputs=[imagen, gold])
    with gr.Tab("Extracción en vivo (API externa)"):
        gr.Markdown(
            "Envia el documento a una API DocuStruct real (VPS) si el Space tiene "
            "`DS_API_URL` configurada."
        )
        fichero = gr.File(label="PDF o imagen de factura", type="filepath")
        salida = gr.Code(label="Resultado de la API", language="json")
        gr.Button("Extraer").click(extraer_en_vivo, inputs=fichero, outputs=salida)

if __name__ == "__main__":
    demo.launch()
