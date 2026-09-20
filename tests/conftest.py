"""Fixtures comunes: entorno aislado (SQLite temporal, cola inline) y facturas."""

import random

import pytest
from faker import Faker

from docustruct.config import get_settings
from docustruct.synth.generator import generar_factura


@pytest.fixture(autouse=True)
def entorno_pruebas(tmp_path, monkeypatch):
    """Aísla cada test: BD SQLite propia, almacenamiento local y cola inline."""
    monkeypatch.setenv("DS_QUEUE_INLINE", "true")
    monkeypatch.setenv("DS_DATABASE_URL", f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setenv("DS_STORAGE_BACKEND", "local")
    monkeypatch.setenv("DS_STORAGE_DIR", str(tmp_path / "originales"))
    monkeypatch.delenv("DS_WEBHOOK_URL", raising=False)
    monkeypatch.setenv("DS_SELF_CONSISTENCY", "false")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def factura_valida():
    """Factura sintética determinista que cuadra y pasa todas las reglas."""
    Faker.seed(1234)
    return generar_factura(Faker("es_ES"), random.Random(1234))


@pytest.fixture
def rng():
    return random.Random(99)
