"""La carpeta space/ no la ejercita el CI: que lo que instala Hugging Face sea instalable."""

from pathlib import Path

import yaml
from packaging.requirements import Requirement
from packaging.version import Version

SPACE = Path(__file__).resolve().parents[1] / "space"


def _cabecera() -> dict:
    return yaml.safe_load((SPACE / "README.md").read_text(encoding="utf-8").split("---")[1])


def _requisitos() -> dict[str, Requirement]:
    lineas = (SPACE / "requirements.txt").read_text(encoding="utf-8").splitlines()
    requisitos = [Requirement(li) for li in lineas if li.strip() and not li.startswith("#")]
    return {requisito.name: requisito for requisito in requisitos}


def test_el_gradio_que_instala_el_space_cumple_sus_requisitos():
    # El Space instala gradio==sdk_version junto a requirements.txt: si no casan, BUILD_ERROR.
    assert _requisitos()["gradio"].specifier.contains(_cabecera()["sdk_version"])


def test_el_space_fija_un_python_para_el_que_existe_pillow_13():
    # Pillow 13 exige Python >= 3.11 y el valor por defecto que documenta Hugging Face es
    # 3.10: sin python_version, `pip install` no encuentra ninguna pillow>=13.0.
    assert _requisitos()["pillow"].specifier.contains("13.0")
    assert Version(_cabecera()["python_version"]) >= Version("3.11")
