# ADR-0002 — Confianza por acuerdo entre pasadas + reglas deterministas (no logprobs)

- **Estado**: aceptada
- **Fecha**: 2026-08-01

## Contexto

La métrica de negocio del proyecto es la **tasa de automatización** (facturas
que no necesitan revisión humana) con una tasa de error acotada en las
auto-aprobadas. Para decidir auto-aprobación hace falta una confianza por
campo. Opciones consideradas:

1. **Logprobs por token**: la señal más directa, pero no todos los backends
   OpenAI-compatible los exponen (Ollama no de forma estable) y mapear tokens a
   campos JSON es frágil.
2. **Self-consistency**: dos pasadas independientes (temperature 0 + variación
   de sampling o simple repetición); el desacuerdo entre pasadas es un detector
   de alucinación barato y agnóstico del backend.
3. **Reglas de negocio deterministas**: un NIF con checksum incorrecto o un
   total que no cuadra con las bases es evidencia dura de error, gratis y
   explicable.

## Decisión

Score por campo **determinista y explicable** combinando:

- presencia/completitud del campo,
- resultado de las reglas (error → 0, warning → 0.5, limpio → 1),
- acuerdo entre 2 pasadas cuando `DS_SELF_CONSISTENCY=true`. Si la segunda
  pasada no da resultado (JSON que no valida tras los reintentos, backend que
  corta), cuenta como desacuerdo en todos los campos: la primera extracción se
  conserva y la factura va a revisión, en vez de quedar en `failed`.

Pesos fijos documentados en `extract/confidence.py`; score global ponderado
(total y NIF del emisor pesan 3×) y decisión `review` si: hay errores de
reglas, el global no llega a `DS_UMBRAL_AUTO_APROBACION`, o un campo crítico
(total, NIF del emisor, número y fecha de emisión) baja de 0.8. Los logprobs quedan como extensión (`TODO(jairo)`) para backends
que los expongan.

## Consecuencias

- (+) Reproducible en tests sin modelo (los tests de confianza no tocan red).
- (+) Explicable ante negocio: "se revisa porque el NIF no valida y las dos
  pasadas discrepan en el total".
- (−) Self-consistency duplica el coste de inferencia; por eso es opt-in y se
  recomienda solo para lotes de alto valor.
