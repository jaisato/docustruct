"""API HTTP de DocuStruct.

Endpoints:

* ``POST /invoices``: sube un PDF/imagen, guarda el original y encola el job.
  El tipo se detecta por el contenido (PDF, PNG, JPEG, WebP o TIFF) y el
  tamaño está limitado por ``DS_MAX_UPLOAD_MB``. El original se guarda antes
  que la fila de la factura: si el almacén no está disponible responde 503 y no
  queda factura ni trabajo encolado. Si la que no está disponible es la cola de
  trabajos (Redis), también responde 503: si el fallo es anterior al envío del
  trabajo deshace la subida (fila y original), porque nadie procesaría una
  factura guardada sin trabajo; si el trabajo se envió y Redis no lo confirmó,
  conserva fila y original y deja la factura en ``failed`` con el motivo, salvo
  que un worker ya la haya tomado.
* ``GET /invoices``: lista con filtro por estado y paginación.
* ``GET /invoices/{id}``: estado + última extracción (factura, validación, confianza).
* ``GET /invoices/{id}/file``: bytes del documento original como adjunto (para
  la UI de revisión); 404 si el original no está en el almacén y 503 si el
  almacén no responde o rechaza la lectura.
* ``POST /invoices/{id}/review``: aprobación o corrección humana; guarda el
  diff campo a campo en ``corrections`` (dataset del data flywheel).
* ``GET /exports/accounting``: libro registro contable de las facturas
  verificadas, en JSON o CSV, paginado y filtrable por estado y moneda.
* ``GET /health``: sonda de vida.

Todos los endpoints salvo ``/health`` exigen ``Authorization: Bearer
<DS_API_TOKEN>``. El middleware ``GuardiaPeticiones`` comprueba el token y el
``Content-Length`` antes de leer el cuerpo de la petición y corta con 413 en
cuanto lo recibido supera el límite de la ruta (cuerpos ``chunked`` incluidos);
``exigir_token`` queda como dependencia de defensa en profundidad.

``subir_factura`` es el único manejador ``async`` (lee el fichero con
``await``); el almacén de originales (boto3 o ficheros) y el encolado (redis-py,
o el trabajo entero con ``DS_QUEUE_INLINE``) son síncronos y van al pool de hilos
de Starlette, el mismo en el que corren los manejadores ``def``: una subida que
espere a un almacén lento (hasta los tiempos de ``DS_S3_*``) no detiene el bucle
de eventos ni las demás peticiones. Con la cola inline, dos subidas pueden así
procesarse a la vez en hilos distintos: PDFium, que no admite llamadas
simultáneas desde varios hilos, va bajo un candado en ``preprocess.pdf``.
"""

import csv
import io
import logging
import secrets
from collections.abc import Iterable
from contextlib import asynccontextmanager
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.exception_handlers import http_exception_handler
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.security.utils import get_authorization_scheme_param
from pydantic import BaseModel, Field
from sqlalchemy import Select, func, select, update
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.websockets import WebSocketClose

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
#: Rutas que reciben documentos en multipart (``subir_factura``): su cuerpo puede
#: ocupar ``DS_MAX_UPLOAD_MB`` más la envoltura.
_RUTAS_SUBIDA = frozenset({"/invoices"})
#: Lo que puede ocupar la envoltura multipart (delimitadores y cabeceras de la
#: parte) por encima de ``DS_MAX_UPLOAD_MB``.
_MARGEN_ENVOLTURA = 1024 * 1024
#: Límite del cuerpo en el resto de rutas, en MB: el único que reciben es el JSON
#: de la revisión, que con la factura completa ocupa unos pocos KB.
_MAX_CUERPO_MB = 1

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


def _error_tamano(max_mb: int) -> HTTPException:
    """413 por cuerpo excesivo, con ``Connection: close`` para no leer el resto."""
    return HTTPException(
        413, f"La petición supera el máximo de {max_mb} MB", headers={"Connection": "close"}
    )


def _limite_cuerpo(ruta: str, rutas_subida: frozenset[str]) -> tuple[int, int]:
    """Bytes de cuerpo que admite ``ruta`` y los MB que anuncia su 413.

    Las subidas admiten ``DS_MAX_UPLOAD_MB`` más la envoltura multipart (el
    tamaño exacto del fichero lo comprueba después ``subir_factura``); el resto
    de rutas, ``_MAX_CUERPO_MB``.
    """
    if ruta in rutas_subida:
        max_mb = get_settings().max_upload_mb
        return max_mb * 1024 * 1024 + _MARGEN_ENVOLTURA, max_mb
    return _MAX_CUERPO_MB * 1024 * 1024, _MAX_CUERPO_MB


def _content_length_excesivo(content_length: str | None, limite: int) -> bool:
    """``Content-Length`` anuncia más de ``limite`` bytes.

    Sin cabecera (``chunked``) o con un valor que no es un entero no decide: el
    servidor rechaza la cabecera malformada y ``_receive_acotado`` cuenta lo que
    llega de verdad.
    """
    return (
        content_length is not None and content_length.isdecimal() and int(content_length) > limite
    )


def _receive_acotado(receive: Receive, limite: int, max_mb: int) -> Receive:
    """``receive`` que lanza el 413 en cuanto el cuerpo recibido supera ``limite``.

    Cubre lo que ``Content-Length`` no puede: un cuerpo ``chunked`` (sin la
    cabecera) o uno que no coincide con lo que anuncia. Starlette vuelca la
    parte de fichero del multipart a un temporal antes de que ``subir_factura``
    lea nada, y la revisión carga el JSON entero en memoria: sin este corte, el
    tamaño solo se comprobaría con el cuerpo ya recibido. FastAPI deja pasar el
    ``HTTPException`` que salga al leer el cuerpo y lo responde su manejador.
    """
    recibidos = 0

    async def receive_acotado() -> Message:
        nonlocal recibidos
        mensaje = await receive()
        if mensaje["type"] == "http.request":
            recibidos += len(mensaje.get("body", b""))
            if recibidos > limite:
                raise _error_tamano(max_mb)
        return mensaje

    return receive_acotado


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
    """Middleware ASGI puro: autenticación y límite del cuerpo antes de leerlo.

    FastAPI lee el cuerpo (multipart o JSON) antes de resolver las
    dependencias, así que ``exigir_token`` y el límite de ``subir_factura`` solo
    actúan con la petición ya recibida entera. Aquí:

    * 401, con la misma política y el mismo JSON que ``exigir_token``, si la ruta
      no es pública y el token falta o no coincide, sin llamar a ``receive``. Un
      WebSocket sin token se cierra con 1008 antes del handshake (el servidor
      responde 403);
    * 413, también sin llamar a ``receive``, si ``Content-Length`` supera el
      límite de la ruta (``_limite_cuerpo``);
    * 413 en cuanto lo recibido supera ese límite (``_receive_acotado``), que es
      lo que acota los cuerpos ``chunked`` o con un ``Content-Length`` que miente.

    Los 401 y 413 llevan ``Connection: close``: sin ella, uvicorn mantiene la
    conexión y, para reutilizarla, recibe y descarta todo el cuerpo anunciado.
    Un cliente con ``Expect: 100-continue`` ni siquiera lo envía: uvicorn solo
    manda el ``100 Continue`` cuando la app llama a ``receive``.
    """

    def __init__(
        self,
        app: ASGIApp,
        rutas_publicas: Iterable[str] = _RUTAS_PUBLICAS,
        rutas_subida: Iterable[str] = _RUTAS_SUBIDA,
    ) -> None:
        self.app = app
        self.rutas_publicas = frozenset(rutas_publicas)
        self.rutas_subida = frozenset(rutas_subida)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):  # lifespan
            await self.app(scope, receive, send)
            return
        ruta = _ruta_peticion(scope)
        cabeceras = Headers(scope=scope)
        autorizada = ruta in self.rutas_publicas or _token_aceptado(
            _credencial_bearer(cabeceras.get("authorization"))
        )
        if scope["type"] == "websocket":
            if autorizada:
                await self.app(scope, receive, send)
            else:
                cierre = WebSocketClose(code=status.WS_1008_POLICY_VIOLATION)
                await cierre(scope, receive, send)
            return
        if not autorizada:
            await self._rechazar(_error_token(), scope, receive, send)
            return
        limite, max_mb = _limite_cuerpo(ruta, self.rutas_subida)
        if _content_length_excesivo(cabeceras.get("content-length"), limite):
            await self._rechazar(_error_tamano(max_mb), scope, receive, send)
            return
        await self.app(scope, _receive_acotado(receive, limite, max_mb), send)

    @staticmethod
    async def _rechazar(error: HTTPException, scope: Scope, receive: Receive, send: Send) -> None:
        """Responde ``error`` sin haber leído el cuerpo y cierra la conexión."""
        error.headers = {**(error.headers or {}), "Connection": "close"}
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


def _descartar_original(invoice_id: str, storage_key: str | None) -> None:
    """Borra el original de una factura que se ha quedado sin fila (mejor esfuerzo).

    Un fallo al borrar solo se registra: el que se responde es el de la base de
    datos o el de la cola, y el objeto huérfano se localiza por el id de la
    factura, que es el prefijo de su clave.
    """
    if not storage_key:
        return
    try:
        storage.borrar_original(storage_key)
    except Exception as exc:  # noqa: BLE001 - no debe tapar el fallo original
        logger.warning(
            "No se ha podido borrar el original huérfano de la factura %s: %s", invoice_id, exc
        )


_ESTADOS_CONTABLES = (models.AUTO_APPROVED, models.APPROVED, models.CORRECTED)
_COLUMNAS_CONTABLES = (
    "invoice_id",
    "estado",
    "origen_extraccion",
    "numero_factura",
    "fecha_emision",
    "fecha_vencimiento",
    "emisor_nombre",
    "emisor_nif",
    "receptor_nombre",
    "receptor_nif",
    "base_imponible",
    "cuota_iva",
    "cuota_recargo",
    "total",
    "moneda",
    "validacion_ok",
)


def _decimal_seguro(valor: object) -> Decimal:
    if valor in (None, ""):
        return Decimal("0.00")
    return Decimal(str(valor)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


#: Columnas numéricas del libro: las genera ``_fila_contable`` con ``f"{:.2f}"``, así
#: que nunca llevan una fórmula y se exportan tal cual (un importe negativo de una
#: factura rectificativa debe seguir siendo un número en la hoja de cálculo).
_COLUMNAS_IMPORTE = frozenset({"base_imponible", "cuota_iva", "cuota_recargo", "total"})


def _celda_csv_segura(valor: object) -> str:
    """Neutraliza el CSV formula injection en los campos de texto (OWASP).

    Se miran los caracteres tras los espacios iniciales, porque las hojas de
    cálculo también evalúan ``" =1+1"``.
    """
    texto = "" if valor is None else str(valor)
    if texto.lstrip(" ")[:1] in ("=", "+", "-", "@", "\t", "\r", "\n"):
        return f"'{texto}"
    return texto


def _celda_csv(columna: str, valor: object) -> str:
    if columna in _COLUMNAS_IMPORTE:
        return str(valor)
    return _celda_csv_segura(valor)


def _fila_contable(factura_db: models.Invoice, extraccion: models.Extraction) -> dict[str, object]:
    factura = extraccion.factura or {}
    emisor = factura.get("emisor") or {}
    receptor = factura.get("receptor") or {}
    desglose = factura.get("desglose_iva") or []
    base = sum((_decimal_seguro(d.get("base")) for d in desglose), Decimal("0.00"))
    cuota_iva = sum((_decimal_seguro(d.get("cuota")) for d in desglose), Decimal("0.00"))
    cuota_recargo = sum(
        (_decimal_seguro(d.get("cuota_recargo")) for d in desglose), Decimal("0.00")
    )
    total = _decimal_seguro(factura.get("total"))
    return {
        "invoice_id": factura_db.id,
        "estado": factura_db.status,
        "origen_extraccion": extraccion.origen,
        "numero_factura": str(factura.get("numero_factura") or ""),
        "fecha_emision": str(factura.get("fecha_emision") or ""),
        "fecha_vencimiento": str(factura.get("fecha_vencimiento") or ""),
        "emisor_nombre": str(emisor.get("nombre") or ""),
        "emisor_nif": str(emisor.get("nif") or ""),
        "receptor_nombre": str(receptor.get("nombre") or ""),
        "receptor_nif": str(receptor.get("nif") or ""),
        "base_imponible": f"{base:.2f}",
        "cuota_iva": f"{cuota_iva:.2f}",
        "cuota_recargo": f"{cuota_recargo:.2f}",
        "total": f"{total:.2f}",
        "moneda": str(factura.get("moneda") or "EUR"),
        "validacion_ok": bool((extraccion.validacion or {}).get("ok", False)),
    }


def _filtrar_libro_contable(consulta: Select, estados: Iterable[str], moneda: str | None) -> Select:
    """Añade a ``consulta`` (desde ``Invoice``) la última extracción y los filtros del libro.

    Todo va en SQL, antes de ``limit``/``offset``: con el filtro de moneda aplicado
    en Python tras el ``LIMIT``, una página de un libro con varias divisas perdía
    facturas. La última extracción de cada factura se resuelve con una subconsulta
    correlacionada (la más reciente por ``created_at`` y, a igualdad, por id) y se
    une como segunda entidad, así que las filas salen como ``(Invoice,
    Extraction)`` sin una consulta más por factura. ``moneda`` se compara con el
    JSON de esa extracción (``JSON_EXTRACT`` en SQLite, ``->>`` en PostgreSQL) con
    el mismo ``EUR`` por defecto que ``_fila_contable``.
    """
    ultima = (
        select(models.Extraction.id)
        .where(models.Extraction.invoice_id == models.Invoice.id)
        .order_by(models.Extraction.created_at.desc(), models.Extraction.id.desc())
        .limit(1)
        .correlate(models.Invoice)
        .scalar_subquery()
    )
    consulta = (
        consulta.join(models.Extraction, models.Extraction.id == ultima)
        .where(models.Invoice.status.in_(tuple(estados)))
        .where(models.Extraction.factura.is_not(None))
    )
    if moneda:
        divisa = func.upper(
            func.coalesce(func.nullif(models.Extraction.factura["moneda"].as_string(), ""), "EUR")
        )
        consulta = consulta.where(divisa == moneda)
    return consulta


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

        # Primero el original y después la fila, en una sola confirmación: ninguna
        # factura guardada se queda sin storage_key y, si el almacén falla, no queda
        # fila ni se encola nada. El id se asigna aquí porque la clave del objeto lo
        # lleva. La subida no va dentro de una transacción abierta: con SQLite
        # bloquearía al resto de escritores mientras dura (hasta los tiempos de
        # espera del almacén). Y va al pool de hilos: boto3 y la E/S de ficheros son
        # síncronos y, en el bucle de eventos, esa misma espera detendría todas las
        # demás peticiones. run_in_threadpool relanza la excepción tal cual.
        factura_db = models.Invoice(id=models.nuevo_id(), filename=nombre, content_type=tipo)
        try:
            factura_db.storage_key = await run_in_threadpool(
                storage.guardar_original, factura_db.id, nombre, datos
            )
        except storage.AlmacenNoDisponible as exc:
            # Mismo criterio y mismo detalle que en GET /invoices/{id}/file: falla un
            # servicio del que depende la API, no la petición. El log identifica la
            # factura por su id, no por la clave (lleva el nombre del fichero).
            logger.error("No se puede guardar el original de la factura %s: %s", factura_db.id, exc)
            raise HTTPException(503, "Almacén de originales no disponible") from exc
        sesion.add(factura_db)
        try:
            sesion.commit()
        except Exception:
            # Sin fila, el original sería un huérfano en el almacén (con el documento
            # dentro): se borra, sin tapar el fallo de la base de datos (500).
            await run_in_threadpool(_descartar_original, factura_db.id, factura_db.storage_key)
            raise

        # También en el pool de hilos: redis-py es síncrono y, con la cola inline, es
        # el trabajo entero (VLM incluido) el que correría en el bucle de eventos. El
        # trabajo inline sigue ejecutándose dentro de esta petición, solo en otro hilo.
        try:
            trabajo = await run_in_threadpool(cola.encolar_procesamiento, factura_db.id)
        except cola.TrabajoSinConfirmar as exc:
            # El trabajo se envió y Redis no respondió: puede estar encolado, y un
            # worker puede estar ya procesando la factura (o haber terminado). No se
            # borra nada. La factura pasa a failed con el motivo, con su original, solo
            # si sigue en received: si un worker ya la ha tomado no se le pisa el
            # estado, y si el trabajo llega después, el propio job la saca de failed.
            # Si no llegó, queda visible entre las fallidas para volver a subirla. Se
            # responde 503 igualmente: la subida no está confirmada.
            logger.error(
                "La cola no ha confirmado el trabajo de la factura %s: %s", factura_db.id, exc
            )
            sesion.execute(
                update(models.Invoice)
                .where(
                    models.Invoice.id == factura_db.id,
                    models.Invoice.status == models.RECEIVED,
                )
                .values(
                    status=models.FAILED,
                    error=(
                        f"{exc}: el trabajo puede haberse encolado igualmente; si la "
                        "factura no cambia de estado, vuelve a subirla"
                    ),
                )
            )
            sesion.commit()
            raise HTTPException(503, "Cola de procesamiento no disponible") from exc
        except cola.ColaNoDisponible as exc:
            # El fallo es anterior al envío: con certeza no hay trabajo y, sin él,
            # nadie procesaría la factura (no hay reencolado). Se deshace la subida
            # entera, primero la fila y después el original (mejor esfuerzo), y se
            # responde 503 como con el almacén caído. Si la fila no se puede borrar,
            # ese fallo es el que se propaga (500): la factura se habría quedado
            # guardada. El log identifica la factura por su id, no por la clave (lleva
            # el nombre del fichero).
            logger.error(
                "No se puede encolar el procesamiento de la factura %s: %s", factura_db.id, exc
            )
            invoice_id, storage_key = factura_db.id, factura_db.storage_key
            sesion.delete(factura_db)
            sesion.commit()
            await run_in_threadpool(_descartar_original, invoice_id, storage_key)
            raise HTTPException(503, "Cola de procesamiento no disponible") from exc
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
        try:
            datos = storage.leer_original(factura_db.storage_key)
        except (storage.OriginalNoEncontrado, ValueError) as exc:
            # Fichero borrado del disco, objeto que falta en S3 o clave local que sale
            # del directorio: 404, no 500. El log identifica la factura, no la clave
            # (lleva el nombre del fichero subido).
            logger.warning("No se puede servir el original de la factura %s: %s", invoice_id, exc)
            raise HTTPException(404, "El original de la factura no está en el almacén") from exc
        except storage.AlmacenNoDisponible as exc:
            # Credenciales, bucket inexistente, conexión o E/S: el original puede
            # existir, así que no es un 404; ni es un fallo de la API, sino de un
            # servicio del que depende: 503, con el mismo JSON que el resto de errores.
            logger.error("No se puede servir el original de la factura %s: %s", invoice_id, exc)
            raise HTTPException(503, "Almacén de originales no disponible") from exc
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

    @app.get("/exports/accounting", response_model=None)
    def exportar_libro_contable(
        sesion: SesionBD,
        formato: Literal["json", "csv"] = "json",
        estado: str | None = None,
        moneda: Annotated[str | None, Query(pattern=r"^[A-Za-z]{3}$")] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 200,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> dict | Response:
        """Libro registro de facturas verificadas (JSON o CSV descargable), paginado.

        Solo entran los estados contables (``auto_approved``, ``approved`` y
        ``corrected``); ``estado`` restringe a uno de ellos y cualquier otro
        valor es un 422: una factura ``received`` o ``needs_review`` aún no está
        verificada y no pertenece al libro. Los filtros se aplican en SQL, antes
        de ``limit``/``offset`` (ver ``_filtrar_libro_contable``), así que
        ``moneda`` no pierde facturas aunque el libro mezcle divisas.

        ``totales`` y ``totales_por_moneda`` suman solo la página devuelta;
        ``total_disponible`` y ``has_more`` (en CSV, las cabeceras
        ``X-Total-Disponible`` y ``X-Has-More``) dicen si hay que pedir la
        siguiente página con ``offset``.
        """
        if estado is not None and estado not in _ESTADOS_CONTABLES:
            raise HTTPException(
                422,
                f"Estado no contable: {estado} (admitidos: {', '.join(_ESTADOS_CONTABLES)})",
            )
        estados = (estado,) if estado else _ESTADOS_CONTABLES
        moneda_filtro = moneda.upper() if moneda else None
        total_disponible = (
            sesion.scalar(
                _filtrar_libro_contable(
                    select(func.count()).select_from(models.Invoice), estados, moneda_filtro
                )
            )
            or 0
        )
        pares = sesion.execute(
            _filtrar_libro_contable(
                select(models.Invoice, models.Extraction), estados, moneda_filtro
            )
            .order_by(models.Invoice.created_at.desc(), models.Invoice.id)
            .limit(limit)
            .offset(offset)
        ).all()
        filas = [_fila_contable(factura_db, extraccion) for factura_db, extraccion in pares]
        has_more = offset + len(filas) < total_disponible

        if formato == "csv":
            buffer = io.StringIO()
            escritor = csv.writer(buffer)
            escritor.writerow(_COLUMNAS_CONTABLES)
            for fila in filas:
                escritor.writerow([_celda_csv(col, fila[col]) for col in _COLUMNAS_CONTABLES])
            return Response(
                content=buffer.getvalue().encode("utf-8"),
                media_type="text/csv; charset=utf-8",
                headers={
                    "Content-Disposition": 'attachment; filename="libro_facturas.csv"',
                    "X-Content-Type-Options": "nosniff",
                    "X-Total-Disponible": str(total_disponible),
                    "X-Has-More": "true" if has_more else "false",
                },
            )

        por_moneda: dict[str, dict[str, Decimal]] = {}
        for f in filas:
            divisa = str(f["moneda"]).upper()
            acum = por_moneda.setdefault(
                divisa,
                {
                    "base_imponible": Decimal("0.00"),
                    "cuota_iva": Decimal("0.00"),
                    "cuota_recargo": Decimal("0.00"),
                    "total": Decimal("0.00"),
                },
            )
            acum["base_imponible"] += Decimal(str(f["base_imponible"]))
            acum["cuota_iva"] += Decimal(str(f["cuota_iva"]))
            acum["cuota_recargo"] += Decimal(str(f["cuota_recargo"]))
            acum["total"] += Decimal(str(f["total"]))

        totales_por_moneda = {
            divisa: {k: f"{v:.2f}" for k, v in acum.items()}
            for divisa, acum in por_moneda.items()
        }
        if not totales_por_moneda:
            totales_unicos: dict[str, str] | None = {
                "base_imponible": "0.00",
                "cuota_iva": "0.00",
                "cuota_recargo": "0.00",
                "total": "0.00",
            }
        elif len(totales_por_moneda) == 1:
            totales_unicos = next(iter(totales_por_moneda.values()))
        else:
            totales_unicos = None

        return {
            "total": len(filas),
            "total_disponible": total_disponible,
            "offset": offset,
            "limit": limit,
            "has_more": has_more,
            "totales": totales_unicos,
            "totales_por_moneda": totales_por_moneda,
            "items": filas,
        }

    return app


app = create_app()
