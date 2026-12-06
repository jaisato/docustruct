"""Almacenamiento del documento original: filesystem local o S3 compatible por flag.

``DS_STORAGE_BACKEND=local`` (por defecto) guarda en ``DS_STORAGE_DIR``;
``DS_STORAGE_BACKEND=s3`` usa boto3 (extra ``[s3]``, import perezoso) contra el
endpoint S3 configurado: cualquier almacén compatible con S3 (RustFS en el
compose). ``minio``, el valor anterior, llega aquí ya normalizado a ``s3``
(ver ``config``).

Los fallos de los dos backends se traducen a dos excepciones del dominio:
``OriginalNoEncontrado`` si el original no está (fichero local inexistente,
``NoSuchKey`` o 404 de S3, solo al leer) y ``AlmacenNoDisponible`` si el almacén
falla por cualquier otro motivo (credenciales, bucket inexistente, conexión,
permisos o E/S del disco), al guardar, leer o borrar. Sus mensajes no incluyen
la clave del objeto, que lleva el nombre del fichero subido, ni el endpoint ni
las credenciales. El cliente S3 lleva tiempos de espera y reintentos acotados
(``DS_S3_*_TIMEOUT_SECONDS`` y ``DS_S3_MAX_ATTEMPTS``), así que un almacén caído
falla en segundos.
"""

import contextlib
import logging
import os
import uuid
from pathlib import Path

from docustruct.config import Ajustes, get_settings

logger = logging.getLogger(__name__)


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
            aws_secret_access_key=ajustes.s3_secret_key.get_secret_value(),
            config=configuracion,
        )
    except ValueError as excepcion:  # botocore: «Invalid endpoint: ...»
        raise AlmacenNoDisponible(
            "Almacén de originales no disponible (configuración S3 no válida: DS_S3_ENDPOINT)"
        ) from excepcion


#: Bytes, en UTF-8, que puede ocupar el nombre guardado: el máximo de un nombre de
#: fichero en ext4, XFS u overlayfs (el almacén local lo usa tal cual) y, como cada
#: carácter ocupa al menos un byte, también cabe en los 255 caracteres de la columna
#: ``invoices.filename``.
MAX_BYTES_NOMBRE = 255
#: Una «extensión» más larga que esto no es una extensión: se acorta con el resto.
_MAX_BYTES_EXTENSION = 16


def normalizar_nombre(filename: str) -> str:
    """Descarta directorios enviados por clientes POSIX o Windows y acota la longitud.

    Un nombre de más de ``MAX_BYTES_NOMBRE`` bytes (300 caracteres, o 150 con tilde)
    hacía fallar la escritura del almacén local con ``ENAMETOOLONG``, que la subida
    respondía como «Almacén de originales no disponible» (503) aunque el almacén
    estuviera bien; con S3 y PostgreSQL, el que fallaba era el commit de la fila (500).
    Se acorta por el final de la raíz y se conserva la extensión.
    """
    nombre = Path(filename.replace("\\", "/")).name
    if nombre in {"", ".", ".."} or "\x00" in nombre:
        raise ValueError("Nombre de archivo no válido")
    return _acortar_nombre(nombre)


def _acortar_nombre(nombre: str) -> str:
    if len(nombre.encode("utf-8")) <= MAX_BYTES_NOMBRE:
        return nombre
    extension = Path(nombre).suffix
    if len(extension.encode("utf-8")) > _MAX_BYTES_EXTENSION:
        extension = ""
    raiz = nombre[: len(nombre) - len(extension)].encode("utf-8")
    # Cortar por bytes puede partir el último carácter: se descarta ese trozo.
    raiz_acortada = raiz[: MAX_BYTES_NOMBRE - len(extension.encode("utf-8"))]
    return raiz_acortada.decode("utf-8", errors="ignore") + extension


def _ruta_local(directorio: Path, clave: str) -> Path:
    raiz = directorio.resolve()
    ruta = (raiz / clave).resolve()
    if ruta == raiz or not ruta.is_relative_to(raiz):
        raise ValueError("La clave queda fuera del directorio de almacenamiento")
    return ruta


def _error_s3(excepcion: Exception) -> tuple[str, int | None]:
    """Código de error y estado HTTP de un ``ClientError`` de botocore."""
    respuesta = getattr(excepcion, "response", {})
    codigo = respuesta.get("Error", {}).get("Code", "?")
    estado = respuesta.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return codigo, estado


def _detalle_botocore(excepcion: Exception) -> str:
    """Qué falló, sin datos sensibles: código de S3 y estado HTTP o, sin respuesta, la clase.

    El mensaje de botocore de un fallo de conexión, tiempo de espera o cuerpo
    cortado lleva la URL con el bucket y la clave del objeto: no se cita.
    """
    from botocore.exceptions import ClientError  # noqa: PLC0415 - llega con boto3

    if isinstance(excepcion, ClientError):
        codigo, estado = _error_s3(excepcion)
        return f"S3: {codigo}, HTTP {estado}"
    return type(excepcion).__name__


def _almacen_no_disponible(excepcion: Exception) -> AlmacenNoDisponible:
    """``AlmacenNoDisponible`` a partir de una excepción de botocore."""
    return AlmacenNoDisponible(
        f"Almacén de originales no disponible ({_detalle_botocore(excepcion)})"
    )


def _almacen_local_no_disponible(excepcion: OSError) -> AlmacenNoDisponible:
    """Permisos, disco lleno, E/S...: el mensaje del sistema lleva la ruta (con la clave)."""
    return AlmacenNoDisponible(
        f"Almacén de originales no disponible ({type(excepcion).__name__})"
    )


#: Respuestas de ``CreateBucket`` cuando el bucket ya existe (otra subida se adelantó).
_BUCKET_YA_EXISTE = frozenset({"BucketAlreadyOwnedByYou", "BucketAlreadyExists"})


def _guardar_s3(ajustes: Ajustes, invoice_id: str, clave: str, datos: bytes) -> None:
    """Sube el objeto, creando el bucket si falta, y traduce los errores de botocore."""
    cliente = _cliente_s3(ajustes)
    from botocore.exceptions import BotoCoreError, ClientError  # noqa: PLC0415 - llega con boto3

    try:
        try:
            cliente.head_bucket(Bucket=ajustes.s3_bucket)
        except ClientError as excepcion:
            # Solo un 404 significa que falta el bucket. Un 403 (credenciales o
            # permisos) o cualquier otra respuesta es el almacén que no está
            # disponible, y crear el bucket no lo arreglaría; sin respuesta del
            # servidor (conexión, tiempo de espera) tampoco se intenta: sería
            # esperar otra ronda de reintentos para nada.
            if _error_s3(excepcion)[1] != 404:
                raise
            try:
                cliente.create_bucket(Bucket=ajustes.s3_bucket)
            except ClientError as excepcion_creacion:
                if _error_s3(excepcion_creacion)[0] not in _BUCKET_YA_EXISTE:
                    raise
        try:
            cliente.put_object(Bucket=ajustes.s3_bucket, Key=clave, Body=datos)
        except (ClientError, BotoCoreError):
            # Fallo ambiguo: el almacén puede haber guardado el objeto aunque la
            # respuesta se perdiera o se agotara la espera en el último reintento.
            # Sin fila que lo referencie sería un huérfano, y cada reintento del
            # cliente dejaría otro con un id nuevo: se borra la clave (mejor
            # esfuerzo) y se relanza el fallo original. Solo aquí: si falló antes
            # (bucket, conexión) no se ha enviado nada que borrar.
            _descartar_objeto(cliente, ajustes.s3_bucket, clave, invoice_id)
            raise
    except (ClientError, BotoCoreError) as excepcion:
        raise _almacen_no_disponible(excepcion) from excepcion


def _descartar_objeto(cliente, bucket: str, clave: str, invoice_id: str) -> None:
    """Borra la clave de una subida fallida (mejor esfuerzo); si no se puede, avisa."""
    from botocore.exceptions import BotoCoreError, ClientError  # noqa: PLC0415 - llega con boto3

    try:
        cliente.delete_object(Bucket=bucket, Key=clave)
    except (ClientError, BotoCoreError) as excepcion:
        logger.warning(
            "No se ha podido borrar el original de la subida fallida de la factura %s: %s",
            invoice_id,
            _detalle_botocore(excepcion),
        )


def guardar_original(invoice_id: str, filename: str, datos: bytes) -> str:
    """Guarda el documento original y devuelve su ``storage_key``.

    Lanza ``AlmacenNoDisponible`` si el almacén falla (conexión, tiempo de espera,
    credenciales, permisos, disco) y ``ValueError`` si el id o el nombre no valen.
    """
    ajustes = get_settings()
    if not invoice_id or invoice_id in {".", ".."} or any(
        char in invoice_id for char in ("/", "\\", "\x00")
    ):
        raise ValueError("Identificador de factura no válido")
    clave = f"{invoice_id}/{normalizar_nombre(filename)}"
    if ajustes.storage_backend == "s3":
        _guardar_s3(ajustes, invoice_id, clave, datos)
    else:
        _guardar_local(ajustes, invoice_id, clave, datos)
    return clave


def _guardar_local(ajustes: Ajustes, invoice_id: str, clave: str, datos: bytes) -> None:
    """Escribe el original en un temporal del mismo directorio y lo renombra encima.

    Así nunca hay un original a medio escribir bajo su nombre definitivo y, si la
    escritura falla (disco lleno, permisos), lo que queda es el temporal, que se
    borra junto con el directorio de la factura: sin fila que lo referencie, un
    fichero parcial sobreviviría a los reintentos ocupando disco.
    """
    ruta = _ruta_local(ajustes.storage_dir, clave)
    temporal = ruta.parent / f".{uuid.uuid4().hex}.parcial"
    try:
        ruta.parent.mkdir(parents=True, exist_ok=True)
        temporal.write_bytes(datos)
        os.replace(temporal, ruta)
    except OSError as excepcion:
        _descartar_parcial(temporal, invoice_id)
        _quitar_directorio_de_factura(ajustes, ruta)  # el recién creado, si quedó vacío
        raise _almacen_local_no_disponible(excepcion) from excepcion


def _descartar_parcial(temporal: Path, invoice_id: str) -> None:
    """Borra el temporal de una escritura fallida (mejor esfuerzo); si no se puede, avisa."""
    try:
        temporal.unlink(missing_ok=True)
    except OSError as excepcion:
        # El mensaje del sistema lleva la ruta: solo la clase y el id de la factura.
        logger.warning(
            "No se ha podido borrar el original a medio escribir de la factura %s: %s",
            invoice_id,
            type(excepcion).__name__,
        )


def _quitar_directorio_de_factura(ajustes: Ajustes, ruta: Path) -> None:
    """Quita el directorio ``invoice_id/`` de ``ruta`` si está vacío; el raíz no se toca."""
    if ruta.parent != ajustes.storage_dir.resolve():
        with contextlib.suppress(OSError):
            ruta.parent.rmdir()


def _leer_s3(ajustes: Ajustes, storage_key: str) -> bytes:
    """Lee el objeto de S3 y traduce los errores de botocore a los del dominio."""
    cliente = _cliente_s3(ajustes)
    from botocore.exceptions import BotoCoreError, ClientError  # noqa: PLC0415 - llega con boto3

    try:
        objeto = cliente.get_object(Bucket=ajustes.s3_bucket, Key=storage_key)
        return objeto["Body"].read()
    except ClientError as excepcion:
        codigo, estado = _error_s3(excepcion)
        # NoSuchBucket también es un 404, pero lo que falta es el bucket (un fallo de
        # configuración), no el original. Sin permiso s3:ListBucket, AWS responde 403
        # AccessDenied aunque solo falte el objeto: no se distingue de unas
        # credenciales sin acceso y cuenta como almacén no disponible.
        if codigo == "NoSuchKey" or (estado == 404 and codigo != "NoSuchBucket"):
            raise OriginalNoEncontrado(
                f"El original no está en el almacén (S3: {codigo}, HTTP {estado})"
            ) from excepcion
        raise _almacen_no_disponible(excepcion) from excepcion
    except BotoCoreError as excepcion:
        raise _almacen_no_disponible(excepcion) from excepcion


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
        raise _almacen_local_no_disponible(excepcion) from excepcion


def borrar_original(storage_key: str) -> None:
    """Borra el original de una subida cuya factura no llegó a guardarse.

    Un original que ya no está no es un error. Lanza ``AlmacenNoDisponible`` si el
    almacén falla; una clave local que sale de ``DS_STORAGE_DIR`` sigue siendo un
    ``ValueError``.
    """
    ajustes = get_settings()
    if ajustes.storage_backend == "s3":
        cliente = _cliente_s3(ajustes)
        from botocore.exceptions import BotoCoreError, ClientError  # noqa: PLC0415

        try:  # DeleteObject responde 204 también si la clave no existe
            cliente.delete_object(Bucket=ajustes.s3_bucket, Key=storage_key)
        except (ClientError, BotoCoreError) as excepcion:
            raise _almacen_no_disponible(excepcion) from excepcion
        return
    ruta = _ruta_local(ajustes.storage_dir, storage_key)
    try:
        ruta.unlink(missing_ok=True)
    except OSError as excepcion:
        raise _almacen_local_no_disponible(excepcion) from excepcion
    _quitar_directorio_de_factura(ajustes, ruta)
