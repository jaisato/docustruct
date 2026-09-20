"""Exporta el JSON Schema versionado de la factura a ``schemas/factura.schema.json``.

Uso: ``docustruct-export-schema [--out schemas/factura.schema.json]``
"""

import argparse
import json
from pathlib import Path

from docustruct.schemas.factura import SCHEMA_VERSION, FacturaExtraida


def exportar(ruta: Path) -> Path:
    """Escribe el esquema (con su versión) y devuelve la ruta escrita."""
    esquema = FacturaExtraida.model_json_schema()
    esquema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    esquema["version"] = SCHEMA_VERSION
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(
        json.dumps(esquema, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return ruta


def main() -> None:
    analizador = argparse.ArgumentParser(description=__doc__)
    analizador.add_argument(
        "--out",
        type=Path,
        default=Path("schemas/factura.schema.json"),
        help="Ruta de salida del esquema JSON",
    )
    argumentos = analizador.parse_args()
    ruta = exportar(argumentos.out)
    print(f"Esquema v{SCHEMA_VERSION} exportado a {ruta}")


if __name__ == "__main__":
    main()
