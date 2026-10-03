"""API HTTP de DocuStruct.

Endpoints:

* ``POST /invoices``: sube un PDF/imagen, guarda el original y encola el job.
  El tipo se detecta por el contenido (PDF, PNG, JPEG, WebP o TIFF) y el
  tamaño está limitado por ``DS_MAX_UPLOAD_MB``.
* ``GET /invoices``: lista con filtro por estado y paginación.
* ``GET /invoices/{id}``: estado + última extracción (factura, validación, confianza).
* ``GET /invoices/{id}/file``: bytes del documento original como adjunto (para
  la UI de revisión).
* ``POST /invoices/{id}/review``: aprobación o corrección humana; guarda el
  diff campo a campo en ``corrections`` (dataset del data flywheel).
* ``GET /health``: sonda de vida.

Todos los endpoints salvo ``/health`` exigen ``Authorization: Bearer
<DS_API_TOKEN>``. El token y el ``Content-Length`` se comprueban en el
middleware ``GuardiaPeticiones`` antes de leer el cuerpo de la petición;
``exigir_token`` queda como dependencia de defensa en profundidad.
"""

import logging
import secrets
from collections.abc import Iterable
from contextlib import asynccontextmanager
from typing import Annotated
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, UploadFile
from fastapi.exception_handlers import http_exception_handler
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.security.utils import get_authorization_scheme_param
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from docustruct import __version__
from docustruct.api.diff import diferencias
from docustruct.config import get_settings
from docustruct.db import base as db_base
from docustruct.db import models
from docustruct.extract import confidence
from docustruct.intake import queue as cola
from docustruct.intake import storage
from docustruct.schemas.factura import SCHEMA_VERSION, FacturaExtraida
from docustruct.validate import rules

logger = logging.getLogger(__name__)

#: Sondas accesibles sin token; todo lo demás lo exige.
_RUTAS_PUBLICAS = frozenset({"/health"})
_esquema_bearer = HTTPBearer(auto_error=False)
_MENSAJE_TOKEN = "Token de API ausente o no válido"
#: Lo que puede ocupar la envoltura multipart (delimitadores y cabeceras de la
#: parte) por encima de ``DS_MAX_UPLOAD_MB`` antes de rechazar por ``Content-Length``.
_MARGEN_ENVOLTURA = 1024 * 1024

#: Firmas (magic bytes) de los formatos que procesa el pipeline. El tipo se
#: decide por el contenido: el MIME y la extensión que declara el cliente no
#: son fiables.
_FIRMAS = (
    (b"%PDF-", "application/pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"II*\x00", "image/tiff"),
    (b"MM\x00*", "image/tiff"),
)
_TIPOS_ADMITIDOS = frozenset({tipo for _, tipo in _FIRMAS} | {"image/webp"})
_TROZO_LECTURA = 1024 * 1024


def _detectar_tipo(datos: bytes) -> str | None:
    """MIME real del documento según sus primeros bytes (None si no se admite)."""
    if datos[:4] == b"RIFF" and datos[8:12] == b"WEBP":
        return "image/webp"
    for firma, tipo in _FIRMAS:
        if datos.startswith(firma):
            return tipo
    return None


def _disposicion_adjunto(nombre: str) -> str:
    """Cabecera ``Content-Disposition`` de descarga (nombres no ASCII según RFC 6266)."""
    codificado = quote(nombre)
    if codificado == nombre:
        return f'attachment; filename="{nombre}"'
    return f"attachment; filename*=utf-8''{codificado}"


class RevisionEntrada(BaseModel):
    """Cuerpo de la revisión humana: factura corregida completa y/o aprobación."""

    factura: dict | None = Field(
        default=None, description="Factura corregida completa (JSON del esquema)"
    )
    aprobar: bool = Field(default=False, description="Aprobar sin cambios")
    notas: str | None = None


def get_db():
    """Dependencia FastAPI: sesión de base de datos por petición."""
    with db_base.crear_sesion() as sesion:
        yield sesion


SesionBD = Annotated[Session, Depends(get_db)]


def _credencial_bearer(authorization: str | None) -> str | None:
    """Credencial de ``Authorization: Bearer <token>``; None si falta o no es Bearer.

    Mismo criterio que ``HTTPBearer(auto_error=False)``, para que el middleware y
    la dependencia acepten exactamente las mismas cabeceras.
    """
    esquema, credencial = get_authorization_scheme_param(authorization)
    if not credencial or esquema.lower() != "bearer":
        return None
    return credencial


def _token_aceptado(credencial: str | None) -> bool:
    """Política de acceso: sin token configurado solo pasa en ``dev``; si no, debe coincidir."""
    ajustes = get_settings()
    token = ajustes.api_token
    if token is None:
        return ajustes.environment == "dev"  # desarrollo sin token: ya se avisó al arrancar
    return credencial is not None and secrets.compare_digest(
        credencial.encode(), token.get_secret_value().encode()
    )


def _error_token() -> HTTPException:
    return HTTPException(401, _MENSAJE_TOKEN, headers={"WWW-Authenticate": "Bearer"})


def _error_tamano(content_length: str | None) -> HTTPException | None:
    """413 si ``Content-Length`` anuncia más de lo admitido, sin leer nada del cuerpo.

    Sin cabecera (``chunked``) o con un valor que no sea un entero no decide: el
    servidor rechaza la cabecera malformada y la lectura por trozos de
    ``subir_factura`` acota el cuerpo.
    """
    if content_length is None or not content_length.isdecimal():
        return None
    max_mb = get_settings().max_upload_mb
    if int(content_length) > max_mb * 1024 * 1024 + _MARGEN_ENVOLTURA:
        return HTTPException(413, f"La petición supera el máximo de {max_mb} MB")
    return None


def _ruta_peticion(scope: Scope) -> str:
    """Ruta sin el ``root_path`` del montaje, tal y como la compara el router."""
    ruta: str = scope["path"]
    raiz: str = scope.get("root_path", "")
    if raiz and ruta.startswith(raiz) and (len(ruta) == len(raiz) or ruta[len(raiz)] == "/"):
        return ruta[len(raiz) :]
    return ruta


def exigir_token(
    request: Request,
    credenciales: Annotated[HTTPAuthorizationCredentials | None, Depends(_esquema_bearer)],
) -> None:
    """Dependencia global: exige ``Authorization: Bearer <DS_API_TOKEN>``.

    Sin token configurado solo deja pasar en ``DS_ENVIRONMENT=dev``. El
    middleware ``GuardiaPeticiones`` aplica la misma política antes de leer el
    cuerpo; esta dependencia queda como defensa en profundidad y declara el
    esquema de seguridad en OpenAPI.
    """
    if getattr(request.scope.get("route"), "path", None) in _RUTAS_PUBLICAS:
        return
    if not _token_aceptado(credenciales.credentials if credenciales else None):
        raise _error_token()


class GuardiaPeticiones:
    """Middleware ASGI puro: autenticación y límite de tamaño sin tocar el cuerpo.

    FastAPI parsea el multipart (``UploadFile``) antes de resolver las
    dependencias, así que ``exigir_token`` llegaba cuando la subida entera ya se
    había leído y volcado a un temporal. Aquí se responde con solo las
    cabeceras, sin llamar nunca a ``receive``:

    * 401, con la misma política y el mismo JSON que ``exigir_token``, si la ruta
      no es pública y el token falta o no coincide;
    * 413 si ``Content-Length`` supera ``DS_MAX_UPLOAD_MB`` más el margen de la
      envoltura multipart. Los cuerpos ``chunked`` los sigue acotando la lectura
      por trozos de ``subir_factura``.

    Al no consumirse el cuerpo, uvicorn descarta lo que llegue tras la respuesta
    y un cliente con ``Expect: 100-continue`` ni siquiera lo envía.
    """

    def __init__(self, app: ASGIApp, rutas_publicas: Iterable[str] = _RUTAS_PUBLICAS) -> None:
        self.app = app
        self.rutas_publicas = frozenset(rutas_publicas)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        cabeceras = Headers(scope=scope)
        autorizada = _ruta_peticion(scope) in self.rutas_publicas or _token_aceptado(
            _credencial_bearer(cabeceras.get("authorization"))
        )
        error = _error_tamano(cabeceras.get("content-length")) if autorizada else _error_token()
        if error is None:
            await self.app(scope, receive, send)
            return
        # El mismo manejador que usa FastAPI para HTTPException: mismo JSON y cabeceras.
        respuesta = await http_exception_handler(Request(scope), error)
        await respuesta(scope, receive, send)


def _comprobar_autenticacion() -> None:
    """Sin ``DS_API_TOKEN`` la API no arranca en producción; en desarrollo avisa."""
    ajustes = get_settings()
    if ajustes.api_token is not None:
        return
    if ajustes.environment == "production":
        raise RuntimeError(
            "DS_API_TOKEN no está definido y DS_ENVIRONMENT=production: "
            "la API no arranca sin autenticación"
        )
    logger.warning(
        "DS_API_TOKEN no está definido: la API acepta peticiones SIN autenticación. "
        "Solo para desarrollo; defínelo antes de exponerla."
    )


@asynccontextmanager
async def _ciclo_vida(app: FastAPI):
    _comprobar_autenticacion()
    db_base.init_db()
    yield


def _resumen(factura_db: models.Invoice) -> dict:
    return {
        "id": factura_db.id,
        "filename": factura_db.filename,
        "estado": factura_db.status,
        "creada": factura_db.created_at.isoformat(),
        "actualizada": factura_db.updated_at.isoformat(),
    }


def _ultima_extraccion(factura_db: models.Invoice) -> models.Extraction | None:
    return factura_db.extractions[-1] if factura_db.extractions else None


def create_app() -> FastAPI:
    """Construye la aplicación FastAPI (factoría para tests y ASGI)."""
    app = FastAPI(
        title="DocuStruct API",
        version=__version__,
        description="Extracción estructurada de facturas españolas con VLM local",
        lifespan=_ciclo_vida,
        dependencies=[Depends(exigir_token)],
    )
    # Las páginas de documentación no son APIRoute y nunca pasaron por
    # exigir_token: siguen siendo públicas, como hasta ahora.
    documentacion = (
        app.openapi_url,
        app.docs_url,
        app.redoc_url,
        app.swagger_ui_oauth2_redirect_url,
    )
    app.add_middleware(
        GuardiaPeticiones,
        rutas_publicas=_RUTAS_PUBLICAS | {url for url in documentacion if url},
    )

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "version": __version__, "schema_version": SCHEMA_VERSION}

    @app.post("/invoices", status_code=201)
    async def subir_factura(file: UploadFile, sesion: SesionBD) -> dict:
        try:
            nombre = storage.normalizar_nombre(file.filename or "documento")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

        max_mb = get_settings().max_upload_mb
        trozos: list[bytes] = []
        leidos = 0
        while trozo := await file.read(_TROZO_LECTURA):
            leidos += len(trozo)
            if leidos > max_mb * 1024 * 1024:
                raise HTTPException(413, f"El fichero supera el máximo de {max_mb} MB")
            trozos.append(trozo)
        datos = b"".join(trozos)
        if not datos:
            raise HTTPException(400, "Fichero vacío")
        tipo = _detectar_tipo(datos)
        if tipo is None:
            raise HTTPException(
                415, "Tipo de documento no soportado: se admiten PDF, PNG, JPEG, WebP y TIFF"
            )

        factura_db = models.Invoice(filename=nombre, content_type=tipo)
        sesion.add(factura_db)
        sesion.commit()

        factura_db.storage_key = storage.guardar_original(factura_db.id, nombre, datos)
        sesion.commit()

        trabajo = cola.encolar_procesamiento(factura_db.id)
        sesion.refresh(factura_db)
        return {**_resumen(factura_db), "job": trabajo}

    @app.get("/invoices")
    def listar_facturas(
        sesion: SesionBD,
        estado: str | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> dict:
        consulta = select(models.Invoice).order_by(models.Invoice.created_at.desc())
        contador = select(func.count()).select_from(models.Invoice)
        if estado:
            if estado not in models.ESTADOS:
                raise HTTPException(422, f"Estado desconocido: {estado}")
            consulta = consulta.where(models.Invoice.status == estado)
            contador = contador.where(models.Invoice.status == estado)
        filas = sesion.scalars(consulta.limit(limit).offset(offset)).all()
        total = sesion.scalar(contador) or 0
        return {"total": total, "items": [_resumen(fila) for fila in filas]}

    @app.get("/invoices/{invoice_id}")
    def detalle_factura(invoice_id: str, sesion: SesionBD) -> dict:
        factura_db = sesion.get(models.Invoice, invoice_id)
        if factura_db is None:
            raise HTTPException(404, "Factura no encontrada")
        extraccion = _ultima_extraccion(factura_db)
        detalle = {**_resumen(factura_db), "error": factura_db.error, "extraccion": None}
        if extraccion is not None:
            detalle["extraccion"] = {
                "origen": extraccion.origen,
                "modelo": extraccion.modelo,
                "intentos": extraccion.intentos,
                "factura": extraccion.factura,
                "validacion": extraccion.validacion,
                "confianza": extraccion.confianza,
            }
        return detalle

    @app.get("/invoices/{invoice_id}/file")
    def fichero_original(invoice_id: str, sesion: SesionBD) -> Response:
        factura_db = sesion.get(models.Invoice, invoice_id)
        if factura_db is None or not factura_db.storage_key:
            raise HTTPException(404, "Original no disponible")
        datos = storage.leer_original(factura_db.storage_key)
        # Siempre como adjunto y sin sniffing, para que el navegador no lo
        # interprete en el origen de la API. Las filas antiguas guardaban el MIME
        # declarado por el cliente: solo se sirven tal cual los tipos admitidos.
        tipo = factura_db.content_type
        return Response(
            content=datos,
            media_type=tipo if tipo in _TIPOS_ADMITIDOS else "application/octet-stream",
            headers={
                "Content-Disposition": _disposicion_adjunto(factura_db.filename),
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.post("/invoices/{invoice_id}/review")
    def revisar_factura(
        invoice_id: str, cuerpo: RevisionEntrada, sesion: SesionBD
    ) -> dict:
        factura_db = sesion.get(models.Invoice, invoice_id)
        if factura_db is None:
            raise HTTPException(404, "Factura no encontrada")
        extraccion = _ultima_extraccion(factura_db)
        if extraccion is None or extraccion.factura is None:
            raise HTTPException(409, "La factura aún no tiene extracción que revisar")

        if cuerpo.factura is None:
            if not cuerpo.aprobar:
                raise HTTPException(422, "Indica 'aprobar' o envía la factura corregida")
            factura_db.status = models.APPROVED
            sesion.commit()
            return {**_resumen(factura_db), "correcciones": 0}

        try:
            corregida = FacturaExtraida.model_validate(cuerpo.factura)
        except Exception as excepcion:
            raise HTTPException(422, f"Factura corregida no válida: {excepcion}") from excepcion

        nueva = corregida.model_dump(mode="json")
        cambios = diferencias(extraccion.factura, nueva)
        for campo, viejo, nuevo in cambios:
            sesion.add(
                models.Correction(
                    invoice_id=factura_db.id,
                    extraction_id=extraccion.id,
                    campo=campo,
                    valor_anterior=viejo,
                    valor_nuevo=nuevo,
                )
            )

        informe = rules.evaluar(corregida)
        conf = confidence.puntuar(corregida, informe)
        sesion.add(
            models.Extraction(
                invoice_id=factura_db.id,
                origen="revision_humana",
                modelo=None,
                intentos=1,
                factura=nueva,
                validacion=informe.model_dump(mode="json"),
                confianza=conf.model_dump(mode="json"),
            )
        )
        factura_db.status = models.CORRECTED if cambios else models.APPROVED
        sesion.commit()
        return {**_resumen(factura_db), "correcciones": len(cambios)}

    return app


app = create_app()
