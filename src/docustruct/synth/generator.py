"""Generador de facturas españolas sintéticas con Faker (es_ES).

Garantías por construcción:

* **NIF/CIF/NIE válidos**: se generan con los algoritmos reales de
  ``docustruct.validate.nif`` (mismo código que valida en producción).
* **Cuadre exacto**: cantidades enteras y precios de 2 decimales hacen los
  importes de línea exactos; bases, cuotas (redondeo half-up) y total se
  derivan aritméticamente, por lo que ``rules.evaluar`` da score 1.0.
* **IVAs mixtos**: los conceptos llevan asociado su tipo real (21/10/4/0 %).

Cada factura se materializa como ``factura_NNNN.pdf`` (fpdf2) +
``factura_NNNN.json`` (ground truth con el esquema versionado).

CLI: ``docustruct-synth --n 20 --out data/synth [--semilla 42] [--recargo]``
"""

import argparse
import json
import random
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from faker import Faker

from docustruct.schemas.factura import DesgloseIva, FacturaExtraida, LineaFactura, Parte
from docustruct.synth.render import factura_a_pdf
from docustruct.validate import nif as nif_mod
from docustruct.validate import rules
from docustruct.validate.totals import RECARGO_OFICIAL, redondear

#: Conceptos realistas con su tipo de IVA español asociado.
CONCEPTOS: tuple[tuple[str, int], ...] = (
    ("Desarrollo de software a medida", 21),
    ("Consultoría técnica (jornada)", 21),
    ("Mantenimiento informático mensual", 21),
    ("Licencia anual de software", 21),
    ("Diseño gráfico y maquetación", 21),
    ("Alojamiento web anual", 21),
    ("Material de oficina", 21),
    ("Servicio de mensajería", 21),
    ("Menú de empresa (comedor)", 10),
    ("Agua mineral embotellada (caja)", 10),
    ("Aceite de oliva virgen extra (5 L)", 10),
    ("Transporte de viajeros (trayecto)", 10),
    ("Pan artesano (lote)", 4),
    ("Leche entera (pack 6 L)", 4),
    ("Libro técnico impreso", 4),
    ("Medicamento de uso humano", 4),
    ("Formación reglada (curso)", 0),
    ("Servicio sanitario exento", 0),
)

SERIES = ("FA", "F", "2026-A", "INV")


def _parte_sintetica(fk: Faker, rng: random.Random) -> Parte:
    """Genera un emisor/receptor con identificador fiscal válido."""
    if rng.random() < 0.30:  # autónomo (DNI o NIE)
        nombre = fk.name()
        identificador = nif_mod.generar_nie(rng) if rng.random() < 0.2 else nif_mod.generar_dni(rng)
    else:  # sociedad (CIF, mayoritariamente A/B)
        nombre = fk.company()
        identificador = nif_mod.generar_cif(rng, organizacion=rng.choice("AABBBBESU"))
    direccion = f"{fk.street_address()}, {fk.postcode()} {fk.city()}"
    return Parte(nombre=nombre, nif=identificador, direccion=direccion)


def generar_factura(
    fk: Faker, rng: random.Random, con_recargo: bool = False
) -> FacturaExtraida:
    """Genera una factura completa cuyo cuadre es exacto por construcción."""
    numero_lineas = rng.randint(2, 5)
    conceptos = rng.sample(CONCEPTOS, k=numero_lineas)

    lineas: list[LineaFactura] = []
    for descripcion, tipo in conceptos:
        cantidad = Decimal(rng.randint(1, 5))
        precio = Decimal(rng.randrange(150, 25_000)) / 100  # 1.50 .. 249.99
        lineas.append(
            LineaFactura(
                descripcion=descripcion,
                cantidad=cantidad,
                precio_unitario=precio,
                tipo_iva=Decimal(tipo),
                importe=redondear(cantidad * precio),
            )
        )

    bases: dict[Decimal, Decimal] = {}
    for linea in lineas:
        bases[linea.tipo_iva] = bases.get(linea.tipo_iva, Decimal("0")) + linea.importe

    desglose: list[DesgloseIva] = []
    total = Decimal("0")
    for tipo, base in sorted(bases.items(), reverse=True):
        cuota = redondear(base * tipo / 100)
        tipo_recargo = cuota_recargo = None
        if con_recargo and tipo in RECARGO_OFICIAL:
            tipo_recargo = RECARGO_OFICIAL[tipo]
            cuota_recargo = redondear(base * tipo_recargo / 100)
        desglose.append(
            DesgloseIva(
                tipo_iva=tipo,
                base=base,
                cuota=cuota,
                tipo_recargo=tipo_recargo,
                cuota_recargo=cuota_recargo,
            )
        )
        total += base + cuota + (cuota_recargo or Decimal("0"))

    fecha_emision = fk.date_between(start_date="-1y", end_date="today")
    factura = FacturaExtraida(
        emisor=_parte_sintetica(fk, rng),
        receptor=_parte_sintetica(fk, rng),
        numero_factura=f"{rng.choice(SERIES)}-{fecha_emision.year}-{rng.randint(1, 9999):04d}",
        fecha_emision=fecha_emision,
        fecha_vencimiento=fecha_emision + timedelta(days=rng.choice((15, 30, 60))),
        lineas=lineas,
        desglose_iva=desglose,
        total=total,
        moneda="EUR",
        observaciones="Factura sintética generada por DocuStruct (datos ficticios).",
    )

    # Invariante del generador: toda factura sintética pasa las reglas sin errores.
    informe = rules.evaluar(factura, tolerancia_centimos=0)
    if informe.errores:
        raise RuntimeError(f"Factura sintética inválida (bug del generador): {informe.errores}")
    return factura


def generar_lote(
    n: int, salida: Path, semilla: int = 42, con_recargo: bool = False
) -> list[tuple[Path, Path]]:
    """Genera ``n`` parejas (pdf, json) deterministas en ``salida``."""
    Faker.seed(semilla)
    fk = Faker("es_ES")
    rng = random.Random(semilla)
    salida.mkdir(parents=True, exist_ok=True)

    parejas: list[tuple[Path, Path]] = []
    for indice in range(1, n + 1):
        factura = generar_factura(fk, rng, con_recargo=con_recargo)
        base = salida / f"factura_{indice:04d}"
        ruta_pdf = factura_a_pdf(factura, base.with_suffix(".pdf"))
        ruta_json = base.with_suffix(".json")
        ruta_json.write_text(
            json.dumps(factura.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        parejas.append((ruta_pdf, ruta_json))
    return parejas


def main() -> None:
    """CLI del generador sintético."""
    analizador = argparse.ArgumentParser(description=__doc__)
    analizador.add_argument("--n", type=int, default=20, help="Número de facturas")
    analizador.add_argument("--out", type=Path, default=Path("data/synth"), help="Directorio")
    analizador.add_argument("--semilla", type=int, default=42, help="Semilla determinista")
    analizador.add_argument(
        "--recargo", action="store_true", help="Incluir recargo de equivalencia"
    )
    argumentos = analizador.parse_args()
    parejas = generar_lote(
        argumentos.n, argumentos.out, semilla=argumentos.semilla, con_recargo=argumentos.recargo
    )
    print(f"Generadas {len(parejas)} facturas sintéticas en {argumentos.out}/")
    for ruta_pdf, _ in parejas:
        print(f"  - {ruta_pdf.name}")


if __name__ == "__main__":
    main()
