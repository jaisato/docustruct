"""Configuración central de DocuStruct.

Todos los ajustes se leen de variables de entorno con prefijo ``DS_``
(por ejemplo ``DS_VLM_BASE_URL``) o de un fichero ``.env`` local.
"""

import logging
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)


class Ajustes(BaseSettings):
    """Ajustes de la aplicación (ver ``.env.example`` para la referencia completa)."""

    model_config = SettingsConfigDict(env_prefix="DS_", env_file=".env", extra="ignore")

    # --- API y persistencia ---------------------------------------------
    #: En ``production`` la API no arranca sin ``api_token``; en ``dev`` solo avisa.
    environment: Literal["dev", "production"] = "dev"
    #: Token Bearer que exige la API en todo salvo ``/health`` (y que envía la UI).
    api_token: SecretStr | None = None
    api_url: str = "http://localhost:8040"
    database_url: str = "sqlite:///./data/docustruct.db"
    #: Tamaño máximo de un documento subido, en MB (413 si se supera).
    max_upload_mb: int = 20

    # --- Cola de trabajos (RQ) ------------------------------------------
    redis_url: str = "redis://localhost:6380/0"
    queue_name: str = "docustruct"
    #: Si es True, los trabajos se ejecutan en el mismo proceso (sin Redis).
    #: Útil para tests y demos sin infraestructura.
    queue_inline: bool = False

    # --- Almacenamiento de originales -----------------------------------
    #: ``s3`` sirve para cualquier almacén compatible con S3 (RustFS en el
    #: compose). ``minio``, el valor anterior, se acepta como alias obsoleto:
    #: se normaliza a ``s3`` y avisa en el log.
    storage_backend: Literal["local", "s3"] = "local"
    storage_dir: Path = Path("./data/originales")
    s3_endpoint: str = "http://localhost:9002"
    s3_bucket: str = "docustruct"
    s3_access_key: str = "minioadmin"
    s3_secret_key: str = "minioadmin"
    #: Tiempos de espera del cliente S3, en segundos, e intentos en total (el
    #: primero incluido) antes de dar el almacén por caído: acotan cuánto tarda el
    #: 503. Con los valores por defecto, un endpoint que no responde falla en
    #: 3 × 3 s más la espera entre reintentos (menos de 3 s), no en minutos como
    #: con los de boto3 (60 s por conexión y por lectura, hasta cinco intentos).
    s3_connect_timeout_seconds: Annotated[float, Field(gt=0)] = 3.0
    s3_read_timeout_seconds: Annotated[float, Field(gt=0)] = 10.0
    s3_max_attempts: Annotated[int, Field(ge=1)] = 3

    # --- Backend VLM (API OpenAI-compatible) ----------------------------
    #: Ollama por defecto; apunta a vLLM cambiando la URL y activando
    #: ``vlm_usar_json_schema`` para guided_json.
    vlm_base_url: str = "http://host.docker.internal:11434/v1"
    vlm_api_key: str = "ollama"
    vlm_model: str = "qwen2.5vl:3b"
    vlm_timeout: float = 120.0
    #: Reintentos con feedback del error de validación (además del primer intento).
    vlm_max_reintentos: int = 2
    #: Enviar ``response_format: json_schema`` si el backend lo soporta.
    vlm_usar_json_schema: bool = False

    # --- Confianza y revisión -------------------------------------------
    #: Segunda pasada del VLM y acuerdo entre ambas como señal de confianza.
    self_consistency: bool = False
    #: Score global mínimo para auto-aprobar sin revisión humana.
    umbral_auto_aprobacion: float = 0.85
    #: Tolerancia del cuadre contable, en céntimos.
    tolerancia_centimos: int = 2

    # --- Preprocesado ----------------------------------------------------
    max_lado_imagen: int = 1280
    max_paginas_pdf: int = 5

    # --- Notificaciones --------------------------------------------------
    #: Si se define, se hace POST con el resultado al terminar cada factura.
    webhook_url: str | None = None

    @field_validator("api_token", mode="before")
    @classmethod
    def _token_vacio_es_none(cls, valor: object) -> object:
        """``DS_API_TOKEN=`` (vacío) equivale a no configurar token."""
        return None if isinstance(valor, str) and not valor.strip() else valor

    @field_validator("storage_backend", mode="before")
    @classmethod
    def _minio_es_s3(cls, valor: object) -> object:
        """``minio`` sigue valiendo (un ``.env`` anterior no se rompe), pero como ``s3``."""
        if valor != "minio":
            return valor
        logger.warning(
            "DS_STORAGE_BACKEND=minio está obsoleto y se trata como s3, que sirve para "
            "cualquier almacén compatible con S3: cambia el valor a s3"
        )
        return "s3"


@lru_cache
def get_settings() -> Ajustes:
    """Devuelve los ajustes cacheados (limpiar con ``get_settings.cache_clear()`` en tests)."""
    return Ajustes()
