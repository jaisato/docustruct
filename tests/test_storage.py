"""Storage must keep uploaded names and stored keys inside its directory."""
from types import SimpleNamespace

import pytest

from docustruct.intake import storage


@pytest.fixture
def local_storage(tmp_path, monkeypatch):
    root = tmp_path / "originales"
    settings = SimpleNamespace(storage_backend="local", storage_dir=root)
    monkeypatch.setattr(storage, "get_settings", lambda: settings)
    return root


@pytest.mark.parametrize("filename", ["../../escape.pdf", "/tmp/escape.pdf", r"C:\temp\escape.pdf"])
def test_upload_keeps_only_basename(local_storage, filename):
    key = storage.guardar_original("invoice", filename, b"document")
    assert key == "invoice/escape.pdf"
    assert storage.leer_original(key) == b"document"
    assert (local_storage / key).is_file()


@pytest.mark.parametrize("invoice_id", ["..", ".", "../other", r"a\b"])
def test_rejects_unsafe_invoice_id(local_storage, invoice_id):
    with pytest.raises(ValueError):
        storage.guardar_original(invoice_id, "file.pdf", b"document")


@pytest.mark.parametrize("key", ["../outside.pdf", "/tmp/outside.pdf"])
def test_rejects_keys_outside_storage(local_storage, key):
    with pytest.raises(ValueError):
        storage.leer_original(key)


def test_symlink_cannot_escape_storage(local_storage, tmp_path):
    local_storage.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (local_storage / "invoice").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        storage.guardar_original("invoice", "file.pdf", b"document")
    assert not (outside / "file.pdf").exists()


def test_roundtrip_preserves_normal_name(local_storage):
    key = storage.guardar_original("invoice", "factura española.pdf", b"original")
    assert key == "invoice/factura española.pdf"
    assert storage.leer_original(key) == b"original"


@pytest.mark.parametrize(
    ("filename", "esperado"),
    [
        ("a" * 300 + ".pdf", "a" * 251 + ".pdf"),
        ("ñ" * 150 + ".pdf", "ñ" * 125 + ".pdf"),
        ("é" * 200 + ".jpeg", "é" * 125 + ".jpeg"),
        ("b" * 400, "b" * 255),
    ],
    ids=["ascii", "dos-bytes", "dos-bytes-extension-larga", "sin-extension"],
)
def test_un_nombre_largo_se_acorta_y_se_guarda(local_storage, filename, esperado):
    """Más de 255 bytes daba ENAMETOOLONG al escribir y la subida respondía 503."""
    key = storage.guardar_original("invoice", filename, b"document")
    assert key == f"invoice/{esperado}"
    assert len(esperado.encode("utf-8")) <= storage.MAX_BYTES_NOMBRE
    assert storage.leer_original(key) == b"document"


def test_un_nombre_que_cabe_no_se_toca():
    nombre = "x" * 251 + ".pdf"
    assert storage.normalizar_nombre(nombre) == nombre


def test_acortar_no_parte_un_caracter_multibyte():
    # 2 + 3 * 85 = 257 bytes: el corte a 251 de la raíz cae dentro de un «€».
    nombre = "ab" + "€" * 85 + ".pdf"
    acortado = storage.normalizar_nombre(nombre)
    assert acortado == "ab" + "€" * 83 + ".pdf"
    assert len(acortado.encode("utf-8")) <= storage.MAX_BYTES_NOMBRE


def test_una_extension_desmesurada_se_acorta_con_el_resto():
    acortado = storage.normalizar_nombre("factura." + "x" * 300)
    assert acortado == ("factura." + "x" * 300)[:255]
