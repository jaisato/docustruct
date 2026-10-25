"""Evaluación F1 por campo: predicciones vs gold JSONs.

Protocolo:

* Los directorios gold y pred se emparejan por *stem* (``factura_0001.json``).
* **Campos escalares** (número, fechas, partes, total): normalización previa
  (mayúsculas/minúsculas y espacios en textos, ``Decimal`` en importes, ISO en
  fechas, normalización de NIF) y después:
  - valor correcto -> TP; valor incorrecto -> FP y FN; predicho de más -> FP;
    ausente estando en gold -> FN.
* **Líneas**: emparejamiento por ``(descripción normalizada, importe)``;
  línea emparejada -> TP; predicha sin pareja -> FP; gold sin pareja -> FN.
  Dentro de cada pareja se evalúan además ``cantidad``, ``precio_unitario`` y
  ``tipo_iva`` como campos propios.
* **micro-F1**: sobre la suma global de TP/FP/FN. **macro-F1**: media de los
  F1 por campo con soporte.

Se imprime una tabla markdown y el proceso termina con código ``2`` si el
micro-F1 queda por debajo del umbral: es el *quality gate* de ``eval.yml``.

CLI: ``docustruct-eval --gold evals/golden --pred data/preds --umbral 0.85``
"""

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from docustruct.validate.nif import normalizar as normalizar_nif

CAMPOS_ESCALARES = (
    "numero_factura",
    "fecha_emision",
    "fecha_vencimiento",
    "emisor.nombre",
    "emisor.nif",
    "receptor.nombre",
    "receptor.nif",
    "total",
)
SUBCAMPOS_LINEA = ("cantidad", "precio_unitario", "tipo_iva")

_RE_FECHA_ES = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")


@dataclass
class Conteo:
    """Acumulador TP/FP/FN de un campo."""

    tp: int = 0
    fp: int = 0
    fn: int = 0

    @property
    def soporte(self) -> int:
        return self.tp + self.fn

    @property
    def precision(self) -> float:
        return self.tp / (self.tp + self.fp) if (self.tp + self.fp) else 0.0

    @property
    def recall(self) -> float:
        return self.tp / (self.tp + self.fn) if (self.tp + self.fn) else 0.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        return 2 * p * r / (p + r) if (p + r) else 0.0


@dataclass
class ResultadoEvaluacion:
    """Resultado agregado de la evaluación."""

    por_campo: dict[str, Conteo] = field(default_factory=dict)
    pares: int = 0
    predicciones_faltantes: list[str] = field(default_factory=list)

    @property
    def micro(self) -> Conteo:
        total = Conteo()
        for conteo in self.por_campo.values():
            total.tp += conteo.tp
            total.fp += conteo.fp
            total.fn += conteo.fn
        return total

    @property
    def macro_f1(self) -> float:
        efes = [c.f1 for c in self.por_campo.values() if c.soporte > 0]
        return sum(efes) / len(efes) if efes else 0.0


# ----------------------------------------------------------------------
# Normalización de valores
# ----------------------------------------------------------------------


def _obtener(datos: dict, ruta: str) -> Any:
    actual: Any = datos
    for parte in ruta.split("."):
        if not isinstance(actual, dict):
            return None
        actual = actual.get(parte)
    return actual


def _norm_texto(valor: Any) -> str | None:
    if valor is None:
        return None
    texto = re.sub(r"\s+", " ", str(valor)).strip().casefold()
    return texto or None


def _norm_numero(valor: Any) -> Decimal | None:
    if valor is None or valor == "":
        return None
    try:
        return Decimal(str(valor))
    except InvalidOperation:
        return None


def _norm_fecha(valor: Any) -> str | None:
    if valor is None or valor == "":
        return None
    texto = str(valor).strip()
    coincidencia = _RE_FECHA_ES.match(texto)
    if coincidencia:
        dia, mes, anio = (int(g) for g in coincidencia.groups())
        try:
            return date(anio, mes, dia).isoformat()
        except ValueError:  # "31/02/2026": una predicción errónea, no un fallo del gate
            return texto
    try:
        return date.fromisoformat(texto[:10]).isoformat()
    except ValueError:
        return texto


def _norm_nif(valor: Any) -> str | None:
    if valor is None:
        return None
    return normalizar_nif(str(valor)) or None


_NORMALIZADORES = {
    "numero_factura": _norm_texto,
    "fecha_emision": _norm_fecha,
    "fecha_vencimiento": _norm_fecha,
    "emisor.nombre": _norm_texto,
    "emisor.nif": _norm_nif,
    "receptor.nombre": _norm_texto,
    "receptor.nif": _norm_nif,
    "total": _norm_numero,
}


def _contar_escalar(conteo: Conteo, gold: Any, pred: Any) -> None:
    if gold is None and pred is None:
        return
    if gold is None:
        conteo.fp += 1
    elif pred is None:
        conteo.fn += 1
    elif gold == pred:
        conteo.tp += 1
    else:  # valor presente pero incorrecto: penaliza precisión y recall
        conteo.fp += 1
        conteo.fn += 1


# ----------------------------------------------------------------------
# Evaluación de un par gold/pred
# ----------------------------------------------------------------------


def _clave_linea(linea: dict) -> tuple:
    return (_norm_texto(linea.get("descripcion")), _norm_numero(linea.get("importe")))


def evaluar_par(gold: dict, pred: dict, conteos: dict[str, Conteo]) -> None:
    """Acumula los conteos de un documento (gold vs pred)."""
    for campo in CAMPOS_ESCALARES:
        normalizar = _NORMALIZADORES[campo]
        _contar_escalar(
            conteos.setdefault(campo, Conteo()),
            normalizar(_obtener(gold, campo)),
            normalizar(_obtener(pred, campo)),
        )

    lineas_gold = list(gold.get("lineas") or [])
    lineas_pred = list(pred.get("lineas") or [])
    conteo_lineas = conteos.setdefault("lineas", Conteo())

    pendientes = list(range(len(lineas_pred)))
    for linea_gold in lineas_gold:
        pareja = next(
            (i for i in pendientes if _clave_linea(lineas_pred[i]) == _clave_linea(linea_gold)),
            None,
        )
        if pareja is None:
            conteo_lineas.fn += 1
            continue
        pendientes.remove(pareja)
        conteo_lineas.tp += 1
        linea_pred = lineas_pred[pareja]
        for subcampo in SUBCAMPOS_LINEA:
            _contar_escalar(
                conteos.setdefault(f"lineas.{subcampo}", Conteo()),
                _norm_numero(linea_gold.get(subcampo)),
                _norm_numero(linea_pred.get(subcampo)),
            )
    conteo_lineas.fp += len(pendientes)


def evaluar_directorios(dir_gold: Path, dir_pred: Path) -> ResultadoEvaluacion:
    """Evalúa todos los ``*.json`` de gold contra sus homólogos en pred."""
    resultado = ResultadoEvaluacion()
    ficheros_gold = sorted(dir_gold.glob("*.json"))
    if not ficheros_gold:
        raise FileNotFoundError(f"No hay ficheros gold *.json en {dir_gold}")

    for fichero_gold in ficheros_gold:
        gold = json.loads(fichero_gold.read_text(encoding="utf-8"))
        fichero_pred = dir_pred / fichero_gold.name
        if fichero_pred.exists():
            pred = json.loads(fichero_pred.read_text(encoding="utf-8"))
        else:
            resultado.predicciones_faltantes.append(fichero_gold.name)
            pred = {}
        evaluar_par(gold, pred, resultado.por_campo)
        resultado.pares += 1
    return resultado


def tabla_markdown(resultado: ResultadoEvaluacion) -> str:
    """Tabla markdown con precisión/recall/F1 por campo + micro/macro."""
    lineas_tabla = [
        "| Campo | Precisión | Recall | F1 | Soporte |",
        "|---|---:|---:|---:|---:|",
    ]
    for campo in sorted(resultado.por_campo):
        conteo = resultado.por_campo[campo]
        lineas_tabla.append(
            f"| {campo} | {conteo.precision:.3f} | {conteo.recall:.3f} "
            f"| {conteo.f1:.3f} | {conteo.soporte} |"
        )
    micro = resultado.micro
    lineas_tabla.append(
        f"| **micro** | **{micro.precision:.3f}** | **{micro.recall:.3f}** "
        f"| **{micro.f1:.3f}** | {micro.soporte} |"
    )
    lineas_tabla.append(f"| **macro-F1** | | | **{resultado.macro_f1:.3f}** | |")
    return "\n".join(lineas_tabla)


def main() -> None:
    """CLI del evaluador (gate de CI por código de salida)."""
    analizador = argparse.ArgumentParser(description=__doc__)
    analizador.add_argument("--gold", type=Path, required=True, help="Directorio gold")
    analizador.add_argument("--pred", type=Path, required=True, help="Directorio predicciones")
    analizador.add_argument("--umbral", type=float, default=0.85, help="micro-F1 mínimo")
    analizador.add_argument("--salida", type=Path, default=None, help="Fichero .md opcional")
    argumentos = analizador.parse_args()

    resultado = evaluar_directorios(argumentos.gold, argumentos.pred)
    tabla = tabla_markdown(resultado)
    print(f"Documentos evaluados: {resultado.pares}")
    if resultado.predicciones_faltantes:
        print(f"AVISO: sin predicción para {resultado.predicciones_faltantes}")
    print()
    print(tabla)
    if argumentos.salida:
        argumentos.salida.parent.mkdir(parents=True, exist_ok=True)
        argumentos.salida.write_text(tabla + "\n", encoding="utf-8")

    micro_f1 = resultado.micro.f1
    print(f"\nmicro-F1 = {micro_f1:.3f} (umbral {argumentos.umbral})")
    if micro_f1 < argumentos.umbral:
        print("RESULTADO: FALLO — por debajo del umbral")
        sys.exit(2)
    print("RESULTADO: OK")


if __name__ == "__main__":
    main()
