---
title: DocuStruct — Facturas ES a JSON
emoji: "🧾"
colorFrom: indigo
colorTo: green
sdk: gradio
sdk_version: "6.32.0"
python_version: "3.12"
app_file: app.py
pinned: false
license: mit
---

# DocuStruct — demo

Extracción estructurada de facturas españolas (VLM local + validación
determinista + revisión humana). Esta demo ligera:

- muestra ejemplos precargados del golden set sintético (PDF + JSON gold), y
- si se configura `DS_API_URL` (variable/Secret del Space apuntando a una API
  DocuStruct externa, p. ej. el VPS) y `DS_API_TOKEN` (Secret con el token de
  esa API), permite subir un PDF/imagen y extraerlo en vivo.

Proyecto completo: <https://github.com/jaisato/docustruct>
