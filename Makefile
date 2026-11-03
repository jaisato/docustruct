# DocuStruct — atajos de desarrollo y operación
# (usa .RECIPEPREFIX para no depender de tabuladores)
.RECIPEPREFIX := >
.PHONY: up down logs test lint fmt synth golden eval eval-selfcheck extract-golden demo schema

## Levanta todo el stack (api 8040, worker, redis 6380, postgres 5435, rustfs 9002/9003, review-ui 7861)
up:
> docker compose up -d --build

## Añade el perfil gpu (Ollama en contenedor con GPU NVIDIA)
up-gpu:
> docker compose --profile gpu up -d --build

down:
> docker compose down

logs:
> docker compose logs -f --tail=100

## Tests (sin red, sin GPU, sin VLM)
test:
> pytest

lint:
> ruff check src tests scripts

fmt:
> ruff format src tests scripts

## Genera 20 facturas sintéticas (PDF + JSON gold) en data/synth/
synth:
> python -m docustruct.synth.generator --n 20 --out data/synth

## Regenera el golden set versionado (5 parejas, semilla fija)
golden:
> python -m docustruct.synth.generator --n 5 --out evals/golden --semilla 2026

## Extrae el golden set con el VLM real (requiere Ollama/vLLM accesible)
extract-golden:
> python scripts/extraer_golden.py --golden evals/golden --out data/preds

## Evalúa F1 por campo de data/preds contra evals/golden (gate: micro-F1 >= 0.85)
eval:
> python -m docustruct.training.eval_field_f1 --gold evals/golden --pred data/preds --umbral 0.85

## Sanidad del evaluador: predicción = gold debe dar F1 = 1.0
eval-selfcheck:
> python -m docustruct.training.eval_field_f1 --gold evals/golden --pred evals/golden --umbral 0.999

## Demo local sin Docker: API (cola inline) + UI de revisión
demo:
> DS_QUEUE_INLINE=true uvicorn docustruct.api.app:app --port 8040 & \
  DS_API_URL=http://localhost:8040 python -m docustruct.review.app

## Exporta el JSON Schema versionado a schemas/factura.schema.json
schema:
> python -m docustruct.schemas.export
