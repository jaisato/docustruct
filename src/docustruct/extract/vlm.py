"""Cliente VLM sobre API OpenAI-compatible (Ollama, vLLM, LM Studio...).

Envía las páginas del documento como imágenes base64 junto con el prompt de
extracción (``prompts/extract_factura.md``, que incrusta el JSON Schema de la
factura) y parsea la respuesta con :mod:`docustruct.extract.parsing`.

Robustez:

* Si el backend soporta salida estructurada (``DS_VLM_USAR_JSON_SCHEMA=true``)
  se envía ``response_format: json_schema`` (vLLM ``guided_json`` vía
  outlines/xgrammar; Ollama *structured outputs*). Es la primera línea de
  defensa.
* Si el JSON no parsea o no valida contra el esquema Pydantic, se reintenta
  añadiendo el error como feedback en la conversación (máx.
  ``DS_VLM_MAX_REINTENTOS`` reintentos).
"""

import json
from importlib import resources

import httpx
from jinja2 import Template
from pydantic import BaseModel, ConfigDict, ValidationError

from docustruct.config import Ajustes, get_settings
from docustruct.extract.parsing import ErrorParseo, parsear_factura
from docustruct.schemas.factura import FacturaExtraida, esquema_para_vlm

_PLANTILLA_FEEDBACK = (
    "Tu respuesta anterior no es válida. Error:\n\n{error}\n\n"
    "Corrige el problema y devuelve UNICAMENTE el objeto JSON conforme al esquema, "
    "sin texto adicional."
)


class ErrorExtraccion(RuntimeError):
    """La extracción falló tras agotar los reintentos."""

    def __init__(self, mensaje: str, respuestas: list[str] | None = None):
        super().__init__(mensaje)
        self.respuestas = respuestas or []


class ResultadoVLM(BaseModel):
    """Resultado de una extracción: factura validada + trazabilidad."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    factura: FacturaExtraida
    respuestas_crudas: list[str]
    intentos: int
    modelo: str


def cargar_prompt_extraccion() -> str:
    """Renderiza el prompt de extracción con el JSON Schema incrustado."""
    plantilla = (
        resources.files("docustruct.prompts").joinpath("extract_factura.md").read_text("utf-8")
    )
    esquema = json.dumps(esquema_para_vlm(), indent=2, ensure_ascii=False)
    return Template(plantilla).render(esquema=esquema)


class ClienteVLM:
    """Cliente de extracción contra un endpoint ``/chat/completions``."""

    def __init__(
        self,
        ajustes: Ajustes | None = None,
        cliente_http: httpx.Client | None = None,
    ) -> None:
        self._ajustes = ajustes or get_settings()
        self._http = cliente_http or httpx.Client(
            base_url=self._ajustes.vlm_base_url.rstrip("/"),
            timeout=self._ajustes.vlm_timeout,
            headers={"Authorization": f"Bearer {self._ajustes.vlm_api_key}"},
        )

    # ------------------------------------------------------------------
    def _mensajes_iniciales(self, imagenes_b64: list[str]) -> list[dict]:
        contenido: list[dict] = [
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/png;base64,{imagen}"},
            }
            for imagen in imagenes_b64
        ]
        contenido.append(
            {
                "type": "text",
                "text": "Extrae los datos de esta factura y devuelve el JSON conforme al esquema.",
            }
        )
        return [
            {"role": "system", "content": cargar_prompt_extraccion()},
            {"role": "user", "content": contenido},
        ]

    def _chat(self, mensajes: list[dict]) -> str:
        carga: dict = {
            "model": self._ajustes.vlm_model,
            "messages": mensajes,
            "temperature": 0,
            "max_tokens": 2048,
        }
        if self._ajustes.vlm_usar_json_schema:
            carga["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "factura_extraida",
                    "strict": True,
                    "schema": esquema_para_vlm(),
                },
            }
        respuesta = self._http.post("/chat/completions", json=carga)
        respuesta.raise_for_status()
        datos = respuesta.json()
        return datos["choices"][0]["message"]["content"] or ""

    # ------------------------------------------------------------------
    def extraer(self, imagenes_b64: list[str]) -> ResultadoVLM:
        """Extrae la factura de las imágenes; reintenta con feedback si no valida."""
        mensajes = self._mensajes_iniciales(imagenes_b64)
        crudas: list[str] = []
        ultimo_error: Exception | None = None

        for intento in range(self._ajustes.vlm_max_reintentos + 1):
            contenido = self._chat(mensajes)
            crudas.append(contenido)
            try:
                factura = parsear_factura(contenido)
            except (ErrorParseo, ValidationError) as excepcion:
                ultimo_error = excepcion
                mensajes = [
                    *mensajes,
                    {"role": "assistant", "content": contenido},
                    {
                        "role": "user",
                        "content": _PLANTILLA_FEEDBACK.format(error=str(excepcion)[:1500]),
                    },
                ]
                continue
            return ResultadoVLM(
                factura=factura,
                respuestas_crudas=crudas,
                intentos=intento + 1,
                modelo=self._ajustes.vlm_model,
            )

        raise ErrorExtraccion(
            f"Extracción fallida tras {len(crudas)} intentos: {ultimo_error}",
            respuestas=crudas,
        )
