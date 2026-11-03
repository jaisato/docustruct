"""Almacenamiento del documento original: filesystem local o S3 compatible por flag.

``DS_STORAGE_BACKEND=local`` (por defecto) guarda en ``DS_STORAGE_DIR``;
``DS_STORAGE_BACKEND=minio`` usa boto3 (extra ``[s3]``, import perezoso)
contra el endpoint S3 configurado: cualquier almacén compatible con S3 (RustFS
en el compose). ``minio`` es solo el nombre histórico del backend.
"""

from pathlib import Path

from docustruct.config import Ajustes, get_settings


def _cliente_s3(ajustes: Ajustes):
    """Cliente boto3 para el almacén compatible con S3 (import perezoso)."""
    try:
        import boto3  # noqa: PLC0415 - import perezoso intencionado
    except ImportError as excepcion:  # pragma: no cover - depende del extra [s3]
        raise ImportError(
            "boto3 no está instalado. Instala el extra: pip install 'docustruct[s3]'"
        ) from excepcion
    return boto3.client(
        "s3",
        endpoint_url=ajustes.s3_endpoint,
        aws_access_key_id=ajustes.s3_access_key,
        aws_secret_access_key=ajustes.s3_secret_key,
    )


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
    if ajustes.storage_backend == "minio":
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


def leer_original(storage_key: str) -> bytes:
    """Recupera los bytes del documento original a partir de su clave."""
    ajustes = get_settings()
    if ajustes.storage_backend == "minio":
        cliente = _cliente_s3(ajustes)
        objeto = cliente.get_object(Bucket=ajustes.s3_bucket, Key=storage_key)
        return objeto["Body"].read()
    return _ruta_local(ajustes.storage_dir, storage_key).read_bytes()
