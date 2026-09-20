"""Fine-tuning LoRA del VLM con el dataset de correcciones — *esqueleto documentado*.

Este módulo cierra el *data flywheel* (ADR-0003): las correcciones humanas de
la tabla ``corrections`` + las facturas sintéticas se convierten en pares
``(imagen, JSON correcto)`` con los que se afina la parte de lenguaje (y
opcionalmente el proyector) del VLM mediante LoRA con **Unsloth vision**.

Plan de implementación (TODO(jairo)):

1. ``construir_dataset``: unir extracciones corregidas (JSON final humano) con
   su imagen original (storage) y añadir sintéticas para equilibrar; formato
   conversacional ``[{"role": "user", "content": [imagen, prompt]}, {"role":
   "assistant", "content": json}]``; splits train/val por factura.
2. ``entrenar``: ``FastVisionModel.from_pretrained("unsloth/Qwen2.5-VL-3B-Instruct-bnb-4bit")``,
   LoRA r=16 alpha=32 sobre proyecciones de lenguaje, ``finetune_vision_layers=False``
   (VRAM 8 GB), 2-3 epochs, batch 1 + gradient accumulation, checkpoints MLflow.
3. ``exportar``: merge + GGUF para Ollama (``ollama create``) o adapter para
   vLLM ``--enable-lora``; publicar en Hugging Face Hub (Jaisato) con model card.
4. Evaluar before/after con ``eval_field_f1`` sobre ``evals/golden`` y exigir
   mejora neta sin regresión en campos críticos (total, emisor.nif).

Ninguna función está implementada: el módulo existe para fijar el contrato y
que la extensión sea un cambio acotado.
"""

from dataclasses import dataclass
from pathlib import Path


@dataclass
class ConfiguracionLoRA:
    """Hiperparámetros del futuro entrenamiento LoRA."""

    modelo_base: str = "unsloth/Qwen2.5-VL-3B-Instruct-bnb-4bit"
    r: int = 16
    alpha: int = 32
    dropout: float = 0.05
    learning_rate: float = 2e-4
    epochs: int = 2
    max_seq_len: int = 2048
    salida: Path = Path("data/lora")


def construir_dataset(destino: Path) -> Path:  # pragma: no cover - stub
    """Construye el dataset (imagen, JSON) desde ``corrections`` + sintéticas.

    TODO(jairo): implementar según el plan del docstring del módulo.
    """
    raise NotImplementedError("Dataset de LoRA pendiente de implementar (TODO(jairo))")


def entrenar(config: ConfiguracionLoRA) -> Path:  # pragma: no cover - stub
    """Lanza el entrenamiento LoRA con Unsloth vision (import perezoso).

    TODO(jairo): implementar; requiere GPU y el paquete ``unsloth`` (no es
    dependencia del proyecto base).
    """
    raise NotImplementedError("Entrenamiento LoRA pendiente de implementar (TODO(jairo))")


def exportar(adapter: Path, formato: str = "gguf") -> Path:  # pragma: no cover - stub
    """Exporta el adapter entrenado (GGUF para Ollama o adapter para vLLM).

    TODO(jairo): implementar y publicar en Hugging Face Hub (Jaisato).
    """
    raise NotImplementedError("Exportación del adapter pendiente (TODO(jairo))")
