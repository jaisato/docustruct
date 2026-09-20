"""Fallback OCR clásico (pytesseract) — *stub* documentado.

El pipeline principal es VLM-first (ver ADR-0001). Este módulo existe como
punto de extensión para dos usos:

1. **Fallback** cuando el VLM no está disponible o falla repetidamente:
   OCR (texto plano) + LLM de texto con el mismo esquema.
2. **Baseline** en la evaluación comparativa VLM vs OCR+LLM.

El import de ``pytesseract`` es perezoso: el paquete solo es necesario si se
instala el extra ``[ocr]`` y hay un binario ``tesseract`` en el sistema
(``apt install tesseract-ocr tesseract-ocr-spa``).

TODO(jairo): implementar el pipeline completo OCR -> LLM de texto:
  - ordenar bloques por posición (columnas de tablas),
  - prompt específico de texto plano reutilizando el JSON Schema,
  - registrar métricas comparativas en la evaluación (eval_field_f1).
"""

from typing import Any


def extraer_texto(imagen: Any, idioma: str = "spa") -> str:
    """Extrae texto plano de una imagen PIL con Tesseract (import perezoso)."""
    try:
        import pytesseract  # noqa: PLC0415 - import perezoso intencionado
    except ImportError as excepcion:  # pragma: no cover - depende del extra [ocr]
        raise ImportError(
            "pytesseract no está instalado. Instala el extra: pip install 'docustruct[ocr]' "
            "y el binario de sistema tesseract-ocr."
        ) from excepcion
    return pytesseract.image_to_string(imagen, lang=idioma)


def extraer_con_ocr(imagenes: list[Any]):  # pragma: no cover - stub
    """Pipeline OCR + LLM de texto (sin implementar).

    TODO(jairo): concatenar el texto de ``extraer_texto`` por página, enviarlo a
    un LLM de texto con el mismo esquema de factura y devolver un
    ``ResultadoVLM`` equivalente para poder comparar ambas rutas.
    """
    raise NotImplementedError("Fallback OCR+LLM pendiente de implementar (TODO(jairo))")
