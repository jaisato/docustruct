"""Ajustes: el backend de almacenamiento ``s3`` y ``minio`` como alias obsoleto."""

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
