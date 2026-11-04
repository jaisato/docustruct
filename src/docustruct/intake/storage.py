"""Almacenamiento del documento original: filesystem local o S3 compatible por flag.

``DS_STORAGE_BACKEND=local`` (por defecto) guarda en ``DS_STORAGE_DIR``;
``DS_STORAGE_BACKEND=s3`` usa boto3 (extra ``[s3]``, import perezoso) contra el
endpoint S3 configurado: cualquier almacén compatible con S3 (RustFS en el
compose). ``minio``, el valor anterior, llega aquí ya normalizado a ``s3``
(ver ``config``).

``leer_original`` traduce los fallos de los dos backends a dos excepciones del
dominio: ``OriginalNoEncontrado`` si el original no está (fichero local
inexistente, ``NoSuchKey`` o 404 de S3) y ``AlmacenNoDisponible`` si el almacén
falla por cualquier otro motivo (credenciales, bucket inexistente, conexión,
permisos o E/S del disco). Sus mensajes no incluyen la clave del objeto, que
lleva el nombre del fichero subido, ni el endpoint ni las credenciales. El
cliente S3 lleva tiempos de espera y reintentos acotados (``DS_S3_*_TIMEOUT_SECONDS``
y ``DS_S3_MAX_ATTEMPTS``), así que un almacén caído falla en segundos.
"""

from pathlib import Path

from docustruct.config import Ajustes, get_settings


class OriginalNoEncontrado(Exception):
    """El original no está en el almacén: fichero local inexistente u objeto S3 que falta."""


class AlmacenNoDisponible(Exception):
    """El almacén no puede servir el original, que puede seguir existiendo."""


def _cliente_s3(ajustes: Ajustes):
    """Cliente boto3 para el almacén compatible con S3 (import perezoso).

    Con tiempos de espera y reintentos acotados (``DS_S3_CONNECT_TIMEOUT_SECONDS``,
    ``DS_S3_READ_TIMEOUT_SECONDS`` y ``DS_S3_MAX_ATTEMPTS``): con los valores por
    defecto de boto3 (60 s por conexión y por lectura y hasta cinco intentos en
    modo ``legacy``), un almacén que no respondía tardaba minutos en dar el 503.
    """
    try:
        import boto3  # noqa: PLC0415 - import perezoso intencionado
        from botocore.config import Config  # noqa: PLC0415 - llega con boto3
    except ImportError as excepcion:  # pragma: no cover - depende del extra [s3]
        raise ImportError(
            "boto3 no está instalado. Instala el extra: pip install 'docustruct[s3]'"
        ) from excepcion
    # ``total_max_attempts`` cuenta el primer intento; ``max_attempts`` en la
    # configuración del cliente serían solo los reintentos (botocore le suma uno).
    # El modo ``standard`` reintenta los fallos de conexión, los tiempos de espera,
    # los 5xx y el throttling, con espera exponencial aleatoria (< 2^(n-1) s antes
    # del intento n, 20 s como máximo).
    configuracion = Config(
        connect_timeout=ajustes.s3_connect_timeout_seconds,
        read_timeout=ajustes.s3_read_timeout_seconds,
        retries={"mode": "standard", "total_max_attempts": ajustes.s3_max_attempts},
    )
    try:
        return boto3.client(
            "s3",
            endpoint_url=ajustes.s3_endpoint,
            aws_access_key_id=ajustes.s3_access_key,
            aws_secret_access_key=ajustes.s3_secret_key,
            config=configuracion,
        )
    except ValueError as excepcion:  # botocore: «Invalid endpoint: ...»
        raise AlmacenNoDisponible(
            "Almacén de originales no disponible (configuración S3 no válida: DS_S3_ENDPOINT)"
        ) from excepcion


def normalizar_nombre(filename: str) -> str:
    """Descarta directorios enviados por clientes POSIX o Windows."""
    nombre = Path(filename.replace("\\", "/")).name
    if nombre in {"", ".", ".."} or "\x00" in nombre:
        raise ValueError("Nombre de archivo no válido")
    return nombre


def _ruta_local(directorio: Path, clave: str) -> Path:
    raiz = directorio.resolve()
    ruta = (raiz / clave).resolve()
    if ruta == raiz or not ruta.is_relative_to(raiz):
        raise ValueError("La clave queda fuera del directorio de almacenamiento")
    return ruta


def guardar_original(invoice_id: str, filename: str, datos: bytes) -> str:
    """Guarda el documento original y devuelve su ``storage_key``."""
    ajustes = get_settings()
    if not invoice_id or invoice_id in {".", ".."} or any(
        char in invoice_id for char in ("/", "\\", "\x00")
    ):
        raise ValueError("Identificador de factura no válido")
    clave = f"{invoice_id}/{normalizar_nombre(filename)}"
    if ajustes.storage_backend == "s3":
        cliente = _cliente_s3(ajustes)
        try:  # crea el bucket si no existe (idempotente)
            cliente.head_bucket(Bucket=ajustes.s3_bucket)
        except Exception:
            cliente.create_bucket(Bucket=ajustes.s3_bucket)
        cliente.put_object(Bucket=ajustes.s3_bucket, Key=clave, Body=datos)
        return clave
    ruta = _ruta_local(ajustes.storage_dir, clave)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_bytes(datos)
    return clave


def _leer_s3(ajustes: Ajustes, storage_key: str) -> bytes:
    """Lee el objeto de S3 y traduce los errores de botocore a los del dominio."""
    cliente = _cliente_s3(ajustes)
    from botocore.exceptions import BotoCoreError, ClientError  # noqa: PLC0415 - llega con boto3

    try:
        objeto = cliente.get_object(Bucket=ajustes.s3_bucket, Key=storage_key)
        return objeto["Body"].read()
    except ClientError as excepcion:
        codigo = excepcion.response.get("Error", {}).get("Code", "?")
        estado = excepcion.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        detalle = f"S3: {codigo}, HTTP {estado}"
        # NoSuchBucket también es un 404, pero lo que falta es el bucket (un fallo de
        # configuración), no el original. Sin permiso s3:ListBucket, AWS responde 403
        # AccessDenied aunque solo falte el objeto: no se distingue de unas
        # credenciales sin acceso y cuenta como almacén no disponible.
        if codigo == "NoSuchKey" or (estado == 404 and codigo != "NoSuchBucket"):
            raise OriginalNoEncontrado(
                f"El original no está en el almacén ({detalle})"
            ) from excepcion
        raise AlmacenNoDisponible(f"Almacén de originales no disponible ({detalle})") from excepcion
    except BotoCoreError as excepcion:
        # Conexión, tiempo de espera o cuerpo cortado: el mensaje de botocore lleva
        # la URL con el bucket y la clave, así que solo se cita la clase.
        raise AlmacenNoDisponible(
            f"Almacén de originales no disponible ({type(excepcion).__name__})"
        ) from excepcion


def leer_original(storage_key: str) -> bytes:
    """Recupera los bytes del documento original a partir de su clave.

    Lanza ``OriginalNoEncontrado`` si el original no está y ``AlmacenNoDisponible``
    si el almacén falla por otro motivo. Una clave local que sale de
    ``DS_STORAGE_DIR`` sigue siendo un ``ValueError``.
    """
    ajustes = get_settings()
    if ajustes.storage_backend == "s3":
        return _leer_s3(ajustes, storage_key)
    ruta = _ruta_local(ajustes.storage_dir, storage_key)
    try:
        return ruta.read_bytes()
    except FileNotFoundError as excepcion:
        raise OriginalNoEncontrado(
            "El original no está en el almacén (fichero local inexistente)"
        ) from excepcion
    except OSError as excepcion:
        # Permisos, E/S del disco...: el mensaje del sistema lleva la ruta (con la
        # clave), así que solo se cita la clase.
        raise AlmacenNoDisponible(
            f"Almacén de originales no disponible ({type(excepcion).__name__})"
        ) from excepcion
