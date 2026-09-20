# ADR-0003 — Data flywheel: correcciones humanas como dataset de fine-tuning

- **Estado**: aceptada
- **Fecha**: 2026-08-01

## Contexto

Un extractor estático se degrada frente a plantillas de factura nuevas. Las
revisiones humanas ya se pagan (son parte del flujo HITL); la pregunta es si
ese trabajo se captura como activo o se pierde.

## Decisión

Cada corrección humana se persiste **dos veces**:

1. La factura corregida completa como nueva `Extraction` con
   `origen=revision_humana` (estado `corrected`): es el nuevo ground truth del
   documento.
2. El **diff campo a campo** en la tabla `corrections`
   (`campo`, `valor_anterior`, `valor_nuevo`): permite analizar en qué campos
   falla el modelo, priorizar prompts/reglas y construir el dataset de
   fine-tuning con pares (imagen, JSON corregido).

El ciclo completo: extracciones dudosas → revisión en la UI Gradio → tabla
`corrections` → dataset (imagen, JSON) → **LoRA del VLM** (Unsloth vision,
esqueleto en `training/lora_vlm.py`) → evaluación before/after con
`eval_field_f1` sobre `evals/golden` → despliegue del modelo v2 solo si mejora
sin regresiones en campos críticos.

El generador sintético alimenta el mismo ciclo desde el día 0 (arranque en
frío sin datos reales) y el golden set versionado en el repo hace de árbitro
estable entre versiones.

## Consecuencias

- (+) El coste de revisión se convierte en mejora medible del modelo
  (la narrativa "flywheel" que se defiende en entrevista con números).
- (+) La tabla `corrections` sirve además de auditoría (quién cambió qué).
- (−) Requiere disciplina de versionado de modelos y del esquema
  (`SCHEMA_VERSION`) para que los datasets antiguos sigan siendo utilizables.
- (−) Datos reales de facturas = PII: el dataset de entrenamiento debe
  anonimizarse o restringirse (documentado como requisito antes de entrenar
  con datos no sintéticos; TODO(jairo) integración con Presidio).
