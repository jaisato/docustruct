# ADR-0001 — Extracción VLM-first con salida guiada por esquema (vs OCR + LLM)

- **Estado**: aceptada
- **Fecha**: 2026-08-01

## Contexto

Hay dos rutas clásicas para extraer datos estructurados de una factura:

1. **OCR + LLM de texto**: Tesseract/PaddleOCR produce texto plano y un LLM lo
   convierte a JSON. Barata en cómputo, pero pierde el *layout* (columnas de
   tablas, celdas alineadas), que en facturas es información crítica; los
   errores de OCR (0/O, 1/l, separadores de miles) se propagan al LLM sin
   posibilidad de corrección visual.
2. **VLM directo**: un modelo visión-lenguaje (Qwen2.5-VL-3B en 8 GB de VRAM)
   lee la imagen y emite el JSON. Entiende tablas y posiciones, y con *guided
   decoding* la salida puede forzarse a cumplir el JSON Schema.

## Decisión

Pipeline **VLM-first** contra una API OpenAI-compatible con dos niveles de
garantía de estructura:

1. **Salida guiada cuando el backend lo permite** (`DS_VLM_USAR_JSON_SCHEMA`):
   vLLM `guided_json` (outlines/xgrammar) u Ollama *structured outputs* con el
   JSON Schema generado desde el modelo Pydantic (`esquema_para_vlm()`).
2. **Parseo robusto + reintento con feedback** siempre: extracción del bloque
   JSON (directo, cercado o balanceado), validación Pydantic y, si falla,
   reintento adjuntando el error de validación (máx. 2 reintentos).

El OCR queda como *fallback* y *baseline* comparativo (`extract/ocr_fallback.py`,
stub documentado con import perezoso de pytesseract).

## Consecuencias

- (+) Sin dependencia de binarios OCR en la ruta principal; una única llamada
  multimodal por documento (o dos con self-consistency).
- (+) El mismo cliente sirve para Ollama (dev) y vLLM (prod) cambiando la URL.
- (−) Requiere GPU (~3–4,5 GB) o un backend remoto; mitigado con la
  arquitectura de API externa configurable (el Space y el VPS apuntan a ella).
- (−) Los VLM pequeños fallan en documentos densos: por eso la validación
  determinista y la cola de revisión humana son parte del diseño, no un extra.

## Alternativas descartadas

- **Servicios cloud (Textract, Document AI)**: coste por página, datos fuera
  del perímetro y cero valor de portfolio local-first.
- **Solo OCR+LLM**: peor techo de calidad en tablas; se mantiene como ablation.
