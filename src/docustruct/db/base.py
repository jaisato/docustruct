"""Motor y sesiones de base de datos.

SQLite por defecto en local (cero infraestructura); PostgreSQL en compose.
Los motores se cachean por URL para reutilizar el pool entre peticiones y
trabajos RQ del mismo proceso.
"""

from pathlib import Path

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import DeclarativeBase, Session

from docustruct.config import get_settings


class Base(DeclarativeBase):
    """Base declarativa de todos los modelos."""


_motores: dict[str, Engine] = {}


def obtener_motor(url: str | None = None) -> Engine:
    """Devuelve (y cachea) el motor para la URL indicada o la configurada."""
    url = url or get_settings().database_url
    if url not in _motores:
        argumentos = {}
        if url.startswith("sqlite"):
            argumentos["connect_args"] = {"check_same_thread": False}
            ruta = url.removeprefix("sqlite:///")
            if ruta and ruta != ":memory:":
                Path(ruta).parent.mkdir(parents=True, exist_ok=True)
        _motores[url] = create_engine(url, **argumentos)
    return _motores[url]


def cerrar_motores() -> None:
    """Cierra las conexiones de los motores cacheados y los olvida.

    Para un proceso del que después se hace ``fork`` (el padre del worker de RQ):
    el hijo heredaría el pool con sus conexiones abiertas, que no se pueden
    compartir entre procesos. El siguiente ``obtener_motor`` crea uno nuevo.
    """
    while _motores:
        _motores.popitem()[1].dispose()


def init_db(url: str | None = None) -> None:
    """Crea las tablas si no existen.

    TODO(jairo): migraciones con Alembic cuando el esquema evolucione.
    """
    from docustruct.db import models  # noqa: F401 - registra los modelos

    Base.metadata.create_all(obtener_motor(url))


def crear_sesion(url: str | None = None) -> Session:
    """Abre una sesión nueva (usar como contexto: ``with crear_sesion() as s:``)."""
    return Session(obtener_motor(url))
