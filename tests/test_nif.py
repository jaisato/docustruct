"""Tests exhaustivos de los algoritmos de validación de NIF/DNI/NIE/CIF.

Los dígitos/letras de control de los casos están calculados a mano con los
algoritmos oficiales (módulo 23 y suma pares/impares del CIF).
"""

import random

import pytest

from docustruct.validate import nif


# ---------------------------- DNI ----------------------------
@pytest.mark.parametrize(
    "valor", ["12345678Z", "00000000T", "99999999R", "00000023T", "12345690A"]
)
def test_dni_validos(valor):
    assert nif.validar_dni(valor)
    assert nif.validar_nif(valor)
    assert nif.tipo_identificador(valor) == "DNI"


@pytest.mark.parametrize(
    "valor",
    ["12345678A", "12345678T", "1234567Z", "123456789Z", "ABCDEFGHZ", "", None, "12 345"],
)
def test_dni_invalidos(valor):
    assert not nif.validar_dni(valor)


def test_dni_normalizacion_espacios_guiones():
    assert nif.validar_dni(" 12.345.678-z ")
    assert nif.validar_nif("12 345 678 Z")


# ---------------------------- NIE ----------------------------
@pytest.mark.parametrize("valor", ["X1234567L", "Y7654321G", "Z1234567R", "X0000000T"])
def test_nie_validos(valor):
    assert nif.validar_nie(valor)
    assert nif.validar_nif(valor)
    assert nif.tipo_identificador(valor) == "NIE"


@pytest.mark.parametrize("valor", ["X1234567T", "Y7654321H", "Z1234567S", "W1234567L"])
def test_nie_invalidos(valor):
    assert not nif.validar_nie(valor)
    assert not nif.validar_nif(valor)


# ---------------------------- NIF especial K/L/M ----------------------------
def test_nif_especial_klm():
    # 1234567 % 23 = 19 -> 'L'
    assert nif.validar_nif_especial("K1234567L")
    assert nif.validar_nif("M1234567L")
    assert not nif.validar_nif_especial("K1234567T")
    assert nif.tipo_identificador("L1234567L") == "NIF_ESPECIAL"


# ---------------------------- CIF ----------------------------
def test_digito_control_cif_conocidos():
    # Controles verificados a mano con el algoritmo oficial (pares + doble de impares)
    assert nif.digito_control_cif("2801586") == 5  # Telefónica A28015865
    assert nif.digito_control_cif("6327260") == 3  # B63272603
    assert nif.digito_control_cif("5881850") == 1  # A58818501


@pytest.mark.parametrize(
    "valor",
    [
        "A28015865",  # control dígito obligatorio (A)
        "B63272603",  # control dígito obligatorio (B)
        "A58818501",
        "Q2818014I",  # control letra obligatoria (Q): D=9 -> 'I'
        "P2800000H",  # control letra obligatoria (P): D=8 -> 'H'
        "V88018502",  # V admite dígito...
        "V8801850B",  # ...o letra (D=2 -> 'B')
    ],
)
def test_cif_validos(valor):
    assert nif.validar_cif(valor)
    assert nif.validar_nif(valor)
    assert nif.tipo_identificador(valor) == "CIF"


@pytest.mark.parametrize(
    "valor",
    [
        "A28015864",   # dígito de control incorrecto
        "B63272600",
        "A5881850A",   # A exige dígito, no letra
        "B6327260C",   # B exige dígito
        "Q28180148",   # Q exige letra, no dígito
        "P28000008",
        "Q2818014J",   # letra incorrecta
        "I12345678",   # letra de organización inexistente
        "B632726",     # longitud incorrecta
    ],
)
def test_cif_invalidos(valor):
    assert not nif.validar_cif(valor)
    assert not nif.validar_nif(valor)


def test_controles_cif_coherentes():
    digito, letra = nif.controles_cif("2818014")
    assert (digito, letra) == ("9", "I")
    with pytest.raises(ValueError):
        nif.digito_control_cif("123")


# ---------------------------- Generadores ----------------------------
def test_generadores_producen_identificadores_validos():
    rng = random.Random(2026)
    for _ in range(200):
        assert nif.validar_dni(nif.generar_dni(rng))
        assert nif.validar_nie(nif.generar_nie(rng))
        assert nif.validar_cif(nif.generar_cif(rng))
        assert nif.validar_nif(nif.generar_identificador(rng))


def test_generar_cif_respeta_tipo_de_control():
    rng = random.Random(7)
    for _ in range(50):
        cif_letra = nif.generar_cif(rng, organizacion="Q")
        assert cif_letra[-1].isalpha() and nif.validar_cif(cif_letra)
        cif_digito = nif.generar_cif(rng, organizacion="B")
        assert cif_digito[-1].isdigit() and nif.validar_cif(cif_digito)
    with pytest.raises(ValueError):
        nif.generar_cif(rng, organizacion="I")
