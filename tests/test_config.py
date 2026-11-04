"""Ajustes: el backend de almacenamiento ``s3`` (``minio`` como alias obsoleto), sus
credenciales (la clave secreta, un ``SecretStr`` que no sale en ``repr``, volcados,
errores ni logs) y los tiempos de espera y reintentos de su cliente."""

import logging

import pytest
from pydantic import ValidationError

from docustruct.config import get_settings


def _backend(monkeypatch, valor: str) -> str:
    monkeypatch.setenv("DS_STORAGE_BACKEND", valor)
    monkeypatch.setenv("DS_S3_ACCESS_KEY", "pruebas")  # el backend s3 las exige
    monkeypatch.setenv("DS_S3_SECRET_KEY", "pruebas-secreta")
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


CREDENCIALES = ("DS_S3_ACCESS_KEY", "DS_S3_SECRET_KEY")


def _sin_credenciales(monkeypatch, backend: str) -> None:
    monkeypatch.setenv("DS_STORAGE_BACKEND", backend)
    for variable in CREDENCIALES:
        monkeypatch.delenv(variable, raising=False)
    get_settings.cache_clear()


@pytest.mark.parametrize("backend", ["s3", "minio"])
def test_s3_sin_credenciales_falla_y_nombra_las_variables(monkeypatch, backend):
    """Ya no hay ``minioadmin`` por defecto; ``minio``, como alias, exige lo mismo que ``s3``."""
    _sin_credenciales(monkeypatch, backend)
    with pytest.raises(ValidationError) as error:
        get_settings()
    mensaje = str(error.value)
    assert "DS_STORAGE_BACKEND=s3 exige DS_S3_ACCESS_KEY y DS_S3_SECRET_KEY" in mensaje
    assert "faltan DS_S3_ACCESS_KEY y DS_S3_SECRET_KEY" in mensaje
    assert ".env.example" in mensaje


@pytest.mark.parametrize(("presente", "ausente"), [CREDENCIALES, CREDENCIALES[::-1]])
@pytest.mark.parametrize("valor_ausente", ["", "   "], ids=["vacia", "en-blanco"])
def test_s3_con_una_sola_credencial_dice_cual_falta(monkeypatch, presente, ausente, valor_ausente):
    _sin_credenciales(monkeypatch, "s3")
    monkeypatch.setenv(presente, "clave-de-pruebas")
    monkeypatch.setenv(ausente, valor_ausente)  # vacía o en blanco, como la pasa compose sin .env
    with pytest.raises(ValidationError, match=f"falta {ausente}\\)"):
        get_settings()


def test_el_error_de_credenciales_no_imprime_los_demas_ajustes(monkeypatch):
    """Un validador del modelo entero recibe todos los ajustes: el error no debe mostrarlos."""
    _sin_credenciales(monkeypatch, "s3")
    monkeypatch.setenv("DS_API_TOKEN", "token-super-secreto")
    monkeypatch.setenv("DS_S3_SECRET_KEY", "clave-super-secreta")
    with pytest.raises(ValidationError, match="falta DS_S3_ACCESS_KEY") as error:
        get_settings()
    assert "secret" not in str(error.value)
    assert "input_value" not in str(error.value)


def test_s3_con_credenciales_arranca(monkeypatch):
    _sin_credenciales(monkeypatch, "s3")
    monkeypatch.setenv("DS_S3_ACCESS_KEY", "docustruct-dev")
    monkeypatch.setenv("DS_S3_SECRET_KEY", "dev-rustfs-cambiame")
    ajustes = get_settings()
    assert ajustes.storage_backend == "s3"
    assert ajustes.s3_access_key == "docustruct-dev"
    assert ajustes.s3_secret_key.get_secret_value() == "dev-rustfs-cambiame"


def test_local_sin_credenciales_arranca(monkeypatch):
    _sin_credenciales(monkeypatch, "local")
    ajustes = get_settings()
    assert ajustes.storage_backend == "local"
    assert (ajustes.s3_access_key, ajustes.s3_secret_key.get_secret_value()) == ("", "")


SECRETO_S3 = "clave-super-secreta-de-s3"


@pytest.fixture
def ajustes_con_secreto(monkeypatch):
    """Backend ``s3`` con una clave secreta reconocible, para comprobar dónde no aparece."""
    _sin_credenciales(monkeypatch, "s3")
    monkeypatch.setenv("DS_S3_ACCESS_KEY", "docustruct-dev")
    monkeypatch.setenv("DS_S3_SECRET_KEY", SECRETO_S3)
    return get_settings()


def test_la_clave_secreta_de_s3_no_sale_en_repr_str_ni_volcados(ajustes_con_secreto):
    """``s3_secret_key`` es un ``SecretStr``, como ``api_token``: el valor solo sale con
    ``get_secret_value()``; ``repr``, ``str`` y los volcados del modelo la enmascaran."""
    ajustes = ajustes_con_secreto
    assert ajustes.s3_secret_key.get_secret_value() == SECRETO_S3
    for texto in (
        repr(ajustes),
        str(ajustes),
        repr(ajustes.s3_secret_key),
        str(ajustes.s3_secret_key),
        ajustes.model_dump_json(),
        repr(ajustes.model_dump()),
    ):
        assert SECRETO_S3 not in texto
        assert "**********" in texto
    assert "docustruct-dev" in repr(ajustes)  # la clave de acceso no es secreta: se sigue viendo


def test_la_clave_secreta_de_s3_no_sale_en_el_log(ajustes_con_secreto, caplog):
    """Un ``logger.info`` con los ajustes (``%s`` o ``%r``) o con la clave no la filtra."""
    registrador = logging.getLogger("docustruct.pruebas.config")
    with caplog.at_level(logging.INFO, logger="docustruct.pruebas.config"):
        registrador.info("ajustes: %s / %r", ajustes_con_secreto, ajustes_con_secreto)
        registrador.info("clave: %s", ajustes_con_secreto.s3_secret_key)
    assert SECRETO_S3 not in caplog.text
    assert caplog.text.count("**********") >= 3


def test_el_error_de_credenciales_no_imprime_la_clave_secreta(monkeypatch):
    """Falta la clave de acceso y la secreta está: el ``ValidationError`` (lo que sale en el
    traceback del arranque) no la muestra. ``errors()`` y ``json()`` llevan por defecto el
    ``input`` crudo del validador del modelo, las cadenas del entorno antes de convertirse
    en ``SecretStr``: no son para el log, y sin ``include_input`` tampoco la llevan."""
    _sin_credenciales(monkeypatch, "s3")
    monkeypatch.setenv("DS_S3_SECRET_KEY", SECRETO_S3)
    with pytest.raises(ValidationError, match="falta DS_S3_ACCESS_KEY") as error:
        get_settings()
    assert SECRETO_S3 not in str(error.value)
    assert SECRETO_S3 not in repr(error.value.errors(include_input=False))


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
