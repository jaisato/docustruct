# ============================================================
# DocuStruct — imagen multi-stage, usuario no root
# Etapa 1: builder (instala el paquete y sus extras en dos venvs)
# ============================================================
FROM python:3.12-slim AS builder

WORKDIR /build
COPY pyproject.toml README.md ./
COPY src ./src

# Dos entornos: gradio (extra [ui]) exige pillow<13 y Pillow 13 corrige decenas de
# CVE de decodificación de imágenes. La API y el worker, que abren los documentos
# subidos, van en /opt/venv sin gradio (y por tanto con el Pillow más reciente);
# la UI de revisión, que solo escucha en loopback, usa /opt/venv-ui.
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir --upgrade pip \
 && /opt/venv/bin/pip install --no-cache-dir ".[s3,postgres]" \
 && python -m venv /opt/venv-ui \
 && /opt/venv-ui/bin/pip install --no-cache-dir --upgrade pip \
 && /opt/venv-ui/bin/pip install --no-cache-dir ".[ui]"

# ============================================================
# Etapa 2: runtime mínimo
# ============================================================
FROM python:3.12-slim

# DS_ENVIRONMENT=production: sin DS_API_TOKEN la API no arranca. Para probar la
# imagen sin token, -e DS_ENVIRONMENT=dev (ver README > Despliegue a producción).
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DS_ENVIRONMENT=production

RUN useradd --create-home --uid 1000 appuser
COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /opt/venv-ui /opt/venv-ui

WORKDIR /app
# Golden set incluido para demos y smoke tests dentro del contenedor
COPY --chown=appuser:appuser evals ./evals
RUN mkdir -p /app/data && chown -R appuser:appuser /app

# UID numérico: un orquestador puede comprobar que no es root sin resolver el nombre.
USER 1000:1000
EXPOSE 8040 7861

# Forma exec: si la petición falla, python termina con código 1 y la sonda falla.
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD ["python", "-c", "import httpx; httpx.get('http://localhost:8040/health', timeout=4).raise_for_status()"]

CMD ["uvicorn", "docustruct.api.app:app", "--host", "0.0.0.0", "--port", "8040"]
