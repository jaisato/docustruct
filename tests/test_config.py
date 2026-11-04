"""Ajustes: el backend de almacenamiento ``s3`` (``minio`` como alias obsoleto) y los
tiempos de espera y reintentos de su cliente."""

import logging

import pytest
from pydantic import ValidationError

from docustruct.config import get_settings


def _backend(monkeypatch, valor: str) -> str:
    monkeypatch.setenv("DS_STORAGE_BACKEND", valor)
    get_settings.cache_clear()
    return get_settings().storage_backend


@pytest.mark.parametrize("valor", ["local", "s3"])
def test_backends_admitidos_sin_aviso(monkeypatch, caplog, valor):
    with caplog.at_level(logging.WARNING, logger="docustruct.config"):
        assert _backend(monkeypatch, valor) == valor
    assert not caplog.records


def test_minio_se_normaliza_a_s3_con_un_solo_aviso(monkeypatch, caplog):
    """Un ``.env`` con el valor anterior sigue funcionando: los ajustes se cachean y el
    aviso sale una vez, no en cada lectura."""
    with caplog.at_level(logging.WARNING, logger="docustruct.config"):
        assert _backend(monkeypatch, "minio") == "s3"
        assert get_settings().storage_backend == "s3"
    avisos = [r for r in caplog.records if r.name == "docustruct.config"]
    assert len(avisos) == 1
    assert avisos[0].levelno == logging.WARNING
    assert "DS_STORAGE_BACKEND=minio está obsoleto" in avisos[0].getMessage()
    assert "cambia el valor a s3" in avisos[0].getMessage()


@pytest.mark.parametrize("valor", ["gcs", ""])
def test_backend_no_valido_falla(monkeypatch, valor):
    with pytest.raises(ValidationError, match="storage_backend"):
        _backend(monkeypatch, valor)


def test_tiempos_y_reintentos_s3_por_defecto():
    ajustes = get_settings()
    assert ajustes.s3_connect_timeout_seconds == 3
    assert ajustes.s3_read_timeout_seconds == 10
    assert ajustes.s3_max_attempts == 3


@pytest.mark.parametrize(
    ("variable", "valor"),
    [
        ("DS_S3_CONNECT_TIMEOUT_SECONDS", "0"),
        ("DS_S3_READ_TIMEOUT_SECONDS", "-1"),
        ("DS_S3_MAX_ATTEMPTS", "0"),
        ("DS_S3_MAX_ATTEMPTS", "1.5"),
        ("DS_S3_MAX_ATTEMPTS", "muchos"),
    ],
)
def test_tiempos_y_reintentos_s3_no_validos_fallan(monkeypatch, variable, valor):
    """Los tiempos han de ser mayores que cero y los intentos, un entero de uno en adelante."""
    monkeypatch.setenv(variable, valor)
    get_settings.cache_clear()
    with pytest.raises(ValidationError, match=variable.removeprefix("DS_").lower()):
        get_settings()
