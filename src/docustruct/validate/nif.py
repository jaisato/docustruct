"""Validación (y generación) de identificadores fiscales españoles.

Implementa los algoritmos oficiales:

* **DNI**: 8 dígitos + letra de control. La letra es
  ``"TRWAGMYFPDXBNJZSQVHLCKE"[numero % 23]`` (tabla oficial del Ministerio
  del Interior).
* **NIE**: ``X``/``Y``/``Z`` + 7 dígitos + letra. Se sustituye la inicial por
  ``0``/``1``/``2`` y se aplica el mismo módulo 23 del DNI.
* **NIF especial** (``K``/``L``/``M``): 7 dígitos + letra; misma letra módulo 23
  calculada sobre los 7 dígitos (menores de 14 años, residentes en el
  extranjero sin DNI y extranjeros sin NIE).
* **CIF / NIF de entidades**: letra de organización + 7 dígitos + control.
  El dígito de control se calcula sumando los dígitos de las posiciones pares
  y, para las impares, el doble reducido a una cifra (suma de sus dígitos):
  ``D = (10 - suma % 10) % 10``. Según la letra de organización, el control es
  obligatoriamente un dígito (``A B E H``), obligatoriamente una letra
  (``N P Q R S W``, con tabla ``JABCDEFGHI``) o cualquiera de los dos
  (``C D F G J U V``).

Las funciones de generación producen identificadores *válidos por
construcción* y se reutilizan en el generador de facturas sintéticas
(``docustruct.synth``) y en los tests.
"""

import random
import re

#: Tabla oficial de letras del DNI/NIE (índice = número % 23).
LETRAS_DNI = "TRWAGMYFPDXBNJZSQVHLCKE"

#: Tabla de letras de control del CIF (índice = dígito de control).
LETRAS_CONTROL_CIF = "JABCDEFGHI"

#: Letras de organización admitidas en un CIF.
LETRAS_ORGANIZACION_CIF = "ABCDEFGHJNPQRSUVW"

#: Organizaciones cuyo control es obligatoriamente una LETRA.
CIF_CONTROL_SOLO_LETRA = "NPQRSW"

#: Organizaciones cuyo control es obligatoriamente un DÍGITO.
CIF_CONTROL_SOLO_DIGITO = "ABEH"

_RE_DNI = re.compile(r"^\d{8}[A-Z]$")
_RE_NIE = re.compile(r"^[XYZ]\d{7}[A-Z]$")
_RE_NIF_ESPECIAL = re.compile(r"^[KLM]\d{7}[A-Z]$")
_RE_CIF = re.compile(r"^[A-HJNP-SUVW]\d{7}[0-9A-J]$")

_EQUIVALENCIA_NIE = {"X": "0", "Y": "1", "Z": "2"}


def normalizar(valor: str | None) -> str:
    """Normaliza un identificador: quita espacios, puntos y guiones y pasa a mayúsculas."""
    if not valor:
        return ""
    return re.sub(r"[\s.\-]", "", valor).upper()


def letra_dni(numero: int) -> str:
    """Letra de control oficial para un número de DNI (módulo 23)."""
    return LETRAS_DNI[numero % 23]


def validar_dni(valor: str | None) -> bool:
    """Comprueba un DNI (8 dígitos + letra de control correcta)."""
    dni = normalizar(valor)
    if not _RE_DNI.match(dni):
        return False
    return dni[8] == letra_dni(int(dni[:8]))


def validar_nie(valor: str | None) -> bool:
    """Comprueba un NIE (X/Y/Z + 7 dígitos + letra de control correcta)."""
    nie = normalizar(valor)
    if not _RE_NIE.match(nie):
        return False
    numero = int(_EQUIVALENCIA_NIE[nie[0]] + nie[1:8])
    return nie[8] == letra_dni(numero)


def validar_nif_especial(valor: str | None) -> bool:
    """Comprueba un NIF especial K/L/M (7 dígitos + letra módulo 23)."""
    nif = normalizar(valor)
    if not _RE_NIF_ESPECIAL.match(nif):
        return False
    return nif[8] == letra_dni(int(nif[1:8]))


def digito_control_cif(centrales: str) -> int:
    """Dígito de control de un CIF a partir de sus 7 dígitos centrales.

    Posiciones pares (2.ª, 4.ª, 6.ª) se suman tal cual; posiciones impares
    (1.ª, 3.ª, 5.ª, 7.ª) se duplican y se suman las cifras del resultado.
    """
    if len(centrales) != 7 or not centrales.isdigit():
        raise ValueError("Se esperan exactamente 7 dígitos centrales")
    suma = 0
    for indice, caracter in enumerate(centrales):
        digito = int(caracter)
        if (indice + 1) % 2 == 0:  # posiciones pares
            suma += digito
        else:  # posiciones impares: doble reducido a una cifra
            doble = digito * 2
            suma += doble // 10 + doble % 10
    return (10 - suma % 10) % 10


def controles_cif(centrales: str) -> tuple[str, str]:
    """Devuelve ``(control_digito, control_letra)`` válidos para esos centrales."""
    digito = digito_control_cif(centrales)
    return str(digito), LETRAS_CONTROL_CIF[digito]


def validar_cif(valor: str | None) -> bool:
    """Comprueba un CIF/NIF de entidad, respetando qué tipo de control exige la letra."""
    cif = normalizar(valor)
    if not _RE_CIF.match(cif):
        return False
    organizacion, centrales, control = cif[0], cif[1:8], cif[8]
    control_digito, control_letra = controles_cif(centrales)
    if organizacion in CIF_CONTROL_SOLO_LETRA:
        return control == control_letra
    if organizacion in CIF_CONTROL_SOLO_DIGITO:
        return control == control_digito
    return control in (control_digito, control_letra)


def tipo_identificador(valor: str | None) -> str | None:
    """Clasifica el identificador por formato: DNI, NIE, NIF_ESPECIAL, CIF o ``None``."""
    identificador = normalizar(valor)
    if _RE_DNI.match(identificador):
        return "DNI"
    if _RE_NIE.match(identificador):
        return "NIE"
    if _RE_NIF_ESPECIAL.match(identificador):
        return "NIF_ESPECIAL"
    if _RE_CIF.match(identificador):
        return "CIF"
    return None


def validar_nif(valor: str | None) -> bool:
    """Valida cualquier identificador fiscal español (DNI, NIE, NIF especial o CIF)."""
    match tipo_identificador(valor):
        case "DNI":
            return validar_dni(valor)
        case "NIE":
            return validar_nie(valor)
        case "NIF_ESPECIAL":
            return validar_nif_especial(valor)
        case "CIF":
            return validar_cif(valor)
        case _:
            return False


# ----------------------------------------------------------------------
# Generación de identificadores válidos (sintéticos)
# ----------------------------------------------------------------------


def generar_dni(rng: random.Random) -> str:
    """Genera un DNI válido por construcción."""
    numero = rng.randrange(1_000_000, 99_999_999)
    return f"{numero:08d}{letra_dni(numero)}"


def generar_nie(rng: random.Random) -> str:
    """Genera un NIE válido por construcción."""
    inicial = rng.choice("XYZ")
    centrales = rng.randrange(0, 9_999_999)
    numero = int(_EQUIVALENCIA_NIE[inicial] + f"{centrales:07d}")
    return f"{inicial}{centrales:07d}{letra_dni(numero)}"


def generar_cif(rng: random.Random, organizacion: str | None = None) -> str:
    """Genera un CIF válido por construcción (letra de organización opcional)."""
    letra = organizacion or rng.choice(LETRAS_ORGANIZACION_CIF)
    if letra not in LETRAS_ORGANIZACION_CIF:
        raise ValueError(f"Letra de organización no válida: {letra!r}")
    centrales = f"{rng.randrange(0, 9_999_999):07d}"
    control_digito, control_letra = controles_cif(centrales)
    if letra in CIF_CONTROL_SOLO_LETRA:
        control = control_letra
    elif letra in CIF_CONTROL_SOLO_DIGITO:
        control = control_digito
    else:
        control = rng.choice([control_digito, control_letra])
    return f"{letra}{centrales}{control}"


def generar_identificador(rng: random.Random) -> str:
    """Genera aleatoriamente un DNI, NIE o CIF válido."""
    return rng.choice([generar_dni, generar_nie, generar_cif])(rng)
