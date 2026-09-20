"""Extrae las facturas del golden set con el VLM real y guarda las predicciones.

Pensado para ``eval.yml`` (runner self-hosted con GPU + Ollama) y para pruebas
manuales locales. No se ejecuta en los tests (requiere backend VLM).

Uso:
    python scripts/extraer_golden.py --golden evals/golden --out data/preds
    docustruct-eval --gold evals/golden --pred data/preds --umbral 0.85
"""

import argparse
import json
import sys
from pathlib import Path

from docustruct.extract.vlm import ClienteVLM, ErrorExtraccion
from docustruct.preprocess import documento_a_imagenes, imagen_a_base64_png


def main() -> None:
    analizador = argparse.ArgumentParser(description=__doc__)
    analizador.add_argument("--golden", type=Path, default=Path("evals/golden"))
    analizador.add_argument("--out", type=Path, default=Path("data/preds"))
    argumentos = analizador.parse_args()

    ficheros_pdf = sorted(argumentos.golden.glob("*.pdf"))
    if not ficheros_pdf:
        print(f"No hay PDFs en {argumentos.golden}", file=sys.stderr)
        sys.exit(1)
    argumentos.out.mkdir(parents=True, exist_ok=True)

    cliente = ClienteVLM()
    fallos = 0
    for fichero in ficheros_pdf:
        imagenes = documento_a_imagenes(fichero.read_bytes(), fichero.name)
        imagenes_b64 = [imagen_a_base64_png(imagen) for imagen in imagenes]
        try:
            resultado = cliente.extraer(imagenes_b64)
        except ErrorExtraccion as excepcion:
            print(f"[FALLO] {fichero.name}: {excepcion}", file=sys.stderr)
            fallos += 1
            continue
        destino = argumentos.out / fichero.with_suffix(".json").name
        destino.write_text(
            json.dumps(resultado.factura.model_dump(mode="json"), indent=2, ensure_ascii=False)
            + "\n",
            encoding="utf-8",
        )
        print(f"[OK] {fichero.name} -> {destino} ({resultado.intentos} intento/s)")

    if fallos:
        print(f"{fallos} documento(s) sin predicción", file=sys.stderr)


if __name__ == "__main__":
    main()
