"""El middleware ``GuardiaPeticiones`` corta por cabeceras antes de leer el cuerpo.

Los tests llaman a la aplicación ASGI directamente con un ``receive`` que falla
si se invoca: así se demuestra que el 401 y el 413 salen sin consumir ni un
byte de la subida. Con ``CuerpoPorTrozos`` se mide cuánto se lee de un cuerpo
sin ``Content-Length`` antes del 413.
"""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from docustruct.api.app import (
    _MARGEN_ENVOLTURA,
    _MAX_CUERPO_MB,
    GuardiaPeticiones,
    create_app,
)
from docustruct.config import get_settings

MULTIPART = "multipart/form-data; boundary=xx"
MIB = 1024 * 1024
INICIO_MULTIPART = (
    b'--xx\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"\r\n'
    b"Content-Type: application/pdf\r\n\r\n%PDF-"
)


def _scope(metodo: str, ruta: str, cabeceras: dict[str, str], root_path: str = "") -> dict:
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": metodo,
        "scheme": "http",
        "path": ruta,
        "raw_path": ruta.encode(),
        "query_string": b"",
        "root_path": root_path,
        "headers": [(k.lower().encode(), v.encode()) for k, v in cabeceras.items()],
        "client": ("127.0.0.1", 1234),
        "server": ("127.0.0.1", 8040),
    }


async def _receive_prohibido() -> dict:
    raise AssertionError("la respuesta debe salir sin leer el cuerpo")


def _llamar(app, scope: dict, receive=_receive_prohibido) -> tuple[int, dict[str, str], bytes]:
    """Ejecuta una petición ASGI y devuelve (estado, cabeceras, cuerpo)."""
    estado: dict = {"cuerpo": b""}

    async def send(mensaje: dict) -> None:
        if mensaje["type"] == "http.response.start":
            estado["status"] = mensaje["status"]
            estado["headers"] = {k.decode(): v.decode() for k, v in mensaje["headers"]}
        elif mensaje["type"] == "http.response.body":
            estado["cuerpo"] += mensaje.get("body", b"")

    asyncio.run(app(scope, receive, send))
    return estado["status"], estado["headers"], estado["cuerpo"]


class AppFalsa:
    """App ASGI interna: registra si la llaman y lee el cuerpo entero."""

    def __init__(self) -> None:
        self.llamadas: list[str] = []
        self.cuerpo = b""

    async def __call__(self, scope, receive, send) -> None:
        self.llamadas.append(scope["type"])
        if scope["type"] != "http":
            return
        while True:
            mensaje = await receive()
            self.cuerpo += mensaje.get("body", b"")
            if not mensaje.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


def _receive_con(cuerpo: bytes):
    pendiente = [cuerpo]

    async def receive() -> dict:
        trozo = pendiente.pop() if pendiente else b""
        return {"type": "http.request", "body": trozo, "more_body": bool(pendiente)}

    return receive


class CuerpoPorTrozos:
    """``receive`` que entrega ``inicio`` y después ``mib`` MiB en trozos de 64 KiB.

    Cuenta lo entregado, que es lo que la app ha leído al responder.
    """

    TROZO = 64 * 1024

    def __init__(self, inicio: bytes, mib: int) -> None:
        self._trozos = [inicio, *[b"0" * self.TROZO] * (mib * MIB // self.TROZO)]
        self._siguiente = 0
        self.entregados = 0

    async def __call__(self) -> dict:
        if self._siguiente == len(self._trozos):
            return {"type": "http.disconnect"}
        trozo = self._trozos[self._siguiente]
        self._siguiente += 1
        self.entregados += len(trozo)
        return {
            "type": "http.request",
            "body": trozo,
            "more_body": self._siguiente < len(self._trozos),
        }


def _app_sin_guardia():
    """La app real sin ``GuardiaPeticiones``: solo queda la dependencia ``exigir_token``."""
    app = create_app()
    # La pila de middlewares se construye en la primera petición.
    app.user_middleware = [m for m in app.user_middleware if m.cls is not GuardiaPeticiones]
    return app


@pytest.fixture
def subida_sin_token() -> dict:
    """POST multipart de 5 MB sin cabecera Authorization."""
    return _scope(
        "POST",
        "/invoices",
        {"content-type": MULTIPART, "content-length": str(5 * 1024 * 1024)},
    )


def test_sin_token_responde_401_sin_leer_el_cuerpo(subida_sin_token):
    estado, cabeceras, cuerpo = _llamar(create_app(), subida_sin_token)
    assert estado == 401
    assert cabeceras["www-authenticate"] == "Bearer"
    assert cabeceras["content-type"] == "application/json"
    # Sin ella, uvicorn recibiría y descartaría los 5 MB para reutilizar la conexión.
    assert cabeceras["connection"] == "close"
    assert json.loads(cuerpo) == {"detail": "Token de API ausente o no válido"}


@pytest.mark.parametrize(
    "authorization",
    [
        "Bearer token-incorrecto",
        "Bearer {token}x",
        "Bearer",
        "Basic dXN1YXJpbzpjbGF2ZQ==",
        "{token}",
    ],
)
def test_token_incorrecto_responde_401_sin_leer_el_cuerpo(authorization, token_api):
    scope = _scope(
        "POST",
        "/invoices",
        {
            "authorization": authorization.format(token=token_api),
            "content-type": MULTIPART,
            "content-length": "1024",
        },
    )
    estado, cabeceras, _ = _llamar(create_app(), scope)
    assert estado == 401
    assert cabeceras["www-authenticate"] == "Bearer"


def test_misma_respuesta_que_la_dependencia(subida_sin_token):
    # El middleware y exigir_token (p. ej. en un GET sin cuerpo) producen el mismo 401.
    _, cabeceras_mw, cuerpo_mw = _llamar(create_app(), subida_sin_token)
    with TestClient(create_app()) as cliente:
        respuesta = cliente.get("/invoices")
    assert respuesta.status_code == 401
    assert respuesta.json() == json.loads(cuerpo_mw)
    assert respuesta.headers["www-authenticate"] == cabeceras_mw["www-authenticate"]


def test_content_length_excesivo_responde_413_sin_leer_el_cuerpo(monkeypatch, token_api):
    monkeypatch.setenv("DS_MAX_UPLOAD_MB", "1")
    get_settings.cache_clear()
    scope = _scope(
        "POST",
        "/invoices",
        {
            "authorization": f"Bearer {token_api}",
            "content-type": MULTIPART,
            "content-length": str(1024 * 1024 + _MARGEN_ENVOLTURA + 1),
        },
    )
    estado, cabeceras, cuerpo = _llamar(create_app(), scope)
    assert estado == 413
    assert cabeceras["content-type"] == "application/json"
    assert cabeceras["connection"] == "close"
    assert json.loads(cuerpo) == {"detail": "La petición supera el máximo de 1 MB"}


def test_revision_con_content_length_excesivo_da_413_sin_leer_el_cuerpo(token_api):
    # Fuera de /invoices el único cuerpo es el JSON de la revisión: límite propio.
    scope = _scope(
        "POST",
        "/invoices/x/review",
        {
            "authorization": f"Bearer {token_api}",
            "content-type": "application/json",
            "content-length": str(_MAX_CUERPO_MB * MIB + 1),
        },
    )
    estado, _, cuerpo = _llamar(create_app(), scope)
    assert estado == 413
    assert json.loads(cuerpo) == {"detail": f"La petición supera el máximo de {_MAX_CUERPO_MB} MB"}


@pytest.mark.parametrize(
    ("ruta", "tipo", "inicio", "limite"),
    [
        ("/invoices", MULTIPART, INICIO_MULTIPART, MIB + _MARGEN_ENVOLTURA),
        ("/invoices/x/review", "application/json", b'{"notas": "', _MAX_CUERPO_MB * MIB),
    ],
    ids=["subida", "revision"],
)
def test_cuerpo_chunked_se_corta_al_superar_el_limite(
    monkeypatch, token_api, ruta, tipo, inicio, limite
):
    # Sin Content-Length nada se decide por cabeceras: el 413 llega en cuanto lo
    # leído supera el límite, no después de recibir (y volcar a disco o a
    # memoria) los 50 MiB.
    monkeypatch.setenv("DS_MAX_UPLOAD_MB", "1")
    get_settings.cache_clear()
    cuerpo = CuerpoPorTrozos(inicio, mib=50)
    scope = _scope(
        "POST",
        ruta,
        {
            "authorization": f"Bearer {token_api}",
            "content-type": tipo,
            "transfer-encoding": "chunked",
        },
    )
    estado, cabeceras, respuesta = _llamar(create_app(), scope, cuerpo)
    assert estado == 413
    assert json.loads(respuesta) == {"detail": "La petición supera el máximo de 1 MB"}
    assert cabeceras["connection"] == "close"
    assert limite < cuerpo.entregados <= limite + CuerpoPorTrozos.TROZO


def test_content_length_que_no_coincide_con_el_cuerpo_no_evita_el_corte(monkeypatch, token_api):
    # Content-Length: 10 junto a Transfer-Encoding: chunked (h11 lee el chunked):
    # la cabecera pasa el filtro, pero lo que se cuenta es lo que llega.
    monkeypatch.setenv("DS_MAX_UPLOAD_MB", "1")
    get_settings.cache_clear()
    cuerpo = CuerpoPorTrozos(INICIO_MULTIPART, mib=50)
    scope = _scope(
        "POST",
        "/invoices",
        {
            "authorization": f"Bearer {token_api}",
            "content-type": MULTIPART,
            "content-length": "10",
            "transfer-encoding": "chunked",
        },
    )
    estado, _, _ = _llamar(create_app(), scope, cuerpo)
    assert estado == 413
    assert cuerpo.entregados <= MIB + _MARGEN_ENVOLTURA + CuerpoPorTrozos.TROZO


def test_content_length_excesivo_tambien_en_rutas_publicas(monkeypatch):
    monkeypatch.setenv("DS_MAX_UPLOAD_MB", "1")
    get_settings.cache_clear()
    scope = _scope("POST", "/health", {"content-length": str(3 * 1024 * 1024)})
    estado, _, _ = _llamar(create_app(), scope)
    assert estado == 413


def test_sin_token_prevalece_sobre_el_tamano(monkeypatch):
    # Un cliente sin token recibe 401 aunque además anuncie un cuerpo excesivo.
    monkeypatch.setenv("DS_MAX_UPLOAD_MB", "1")
    get_settings.cache_clear()
    scope = _scope("POST", "/invoices", {"content-length": str(3 * 1024 * 1024)})
    estado, _, _ = _llamar(create_app(), scope)
    assert estado == 401


def test_content_length_dentro_del_margen_llega_a_la_app(monkeypatch, token_api):
    monkeypatch.setenv("DS_MAX_UPLOAD_MB", "1")
    get_settings.cache_clear()
    interna = AppFalsa()
    scope = _scope(
        "POST",
        "/invoices",
        {
            "authorization": f"Bearer {token_api}",
            "content-length": str(1024 * 1024 + _MARGEN_ENVOLTURA),
        },
    )
    estado, _, _ = _llamar(GuardiaPeticiones(interna), scope, _receive_con(b"datos"))
    assert estado == 200
    assert interna.llamadas == ["http"]


@pytest.mark.parametrize("content_length", [None, "no-es-un-numero", "-1", "1e9"])
def test_sin_content_length_valido_no_decide(content_length, token_api):
    # Cuerpos chunked o cabeceras malformadas: no decide la cabecera, sino lo que
    # llega (o el servidor, que rechaza las malformadas).
    interna = AppFalsa()
    cabeceras = {"authorization": f"Bearer {token_api}"}
    if content_length is not None:
        cabeceras["content-length"] = content_length
    estado, _, _ = _llamar(
        GuardiaPeticiones(interna), _scope("POST", "/invoices", cabeceras), _receive_con(b"x")
    )
    assert estado == 200


def test_con_token_valido_la_app_lee_el_cuerpo(token_api):
    interna = AppFalsa()
    scope = _scope(
        "POST",
        "/invoices",
        {"authorization": f"Bearer {token_api}", "content-type": MULTIPART, "content-length": "5"},
    )
    estado, _, cuerpo = _llamar(GuardiaPeticiones(interna), scope, _receive_con(b"datos"))
    assert estado == 200
    assert cuerpo == b"ok"
    assert interna.cuerpo == b"datos"


@pytest.mark.parametrize(
    ("ruta", "root_path"),
    [("/health", ""), ("/api/health", "/api")],
)
def test_ruta_publica_pasa_sin_token(ruta, root_path):
    interna = AppFalsa()
    estado, _, _ = _llamar(
        GuardiaPeticiones(interna), _scope("GET", ruta, {}, root_path), _receive_con(b"")
    )
    assert estado == 200
    assert interna.llamadas == ["http"]


@pytest.mark.parametrize("ruta", ["/healthz", "/health/", "/api/health"])
def test_ruta_parecida_a_la_publica_exige_token(ruta):
    interna = AppFalsa()
    estado, _, _ = _llamar(GuardiaPeticiones(interna), _scope("GET", ruta, {}))
    assert estado == 401
    assert interna.llamadas == []


def test_desarrollo_sin_token_deja_pasar(monkeypatch):
    monkeypatch.setenv("DS_API_TOKEN", "")
    get_settings.cache_clear()
    interna = AppFalsa()
    estado, _, _ = _llamar(
        GuardiaPeticiones(interna), _scope("POST", "/invoices", {}), _receive_con(b"x")
    )
    assert estado == 200


def test_produccion_con_token_lo_exige(monkeypatch, token_api):
    monkeypatch.setenv("DS_ENVIRONMENT", "production")
    get_settings.cache_clear()
    interna = AppFalsa()
    guardia = GuardiaPeticiones(interna)
    assert _llamar(guardia, _scope("GET", "/invoices", {}))[0] == 401
    autorizado = {"authorization": f"Bearer {token_api}"}
    assert _llamar(guardia, _scope("GET", "/invoices", autorizado), _receive_con(b""))[0] == 200


def test_produccion_sin_token_configurado_da_401(monkeypatch):
    # En production sin DS_API_TOKEN la API no arranca; si aun así llega una
    # petición (p. ej. sin lifespan), no pasa nada salvo /health.
    monkeypatch.setenv("DS_ENVIRONMENT", "production")
    monkeypatch.setenv("DS_API_TOKEN", "")
    get_settings.cache_clear()
    interna = AppFalsa()
    guardia = GuardiaPeticiones(interna)
    assert _llamar(guardia, _scope("GET", "/invoices", {}))[0] == 401
    assert _llamar(guardia, _scope("GET", "/invoices", {"authorization": "Bearer x"}))[0] == 401
    assert interna.llamadas == []
    assert _llamar(guardia, _scope("GET", "/health", {}), _receive_con(b""))[0] == 200


def test_otros_tipos_de_scope_pasan_de_largo():
    interna = AppFalsa()
    asyncio.run(GuardiaPeticiones(interna)({"type": "lifespan"}, _receive_prohibido, None))
    assert interna.llamadas == ["lifespan"]


def _scope_websocket(cabeceras: dict[str, str]) -> dict:
    return {**_scope("GET", "/ws", cabeceras), "type": "websocket", "scheme": "ws"}


def test_websocket_sin_token_se_cierra_antes_del_handshake():
    interna = AppFalsa()
    enviados: list[dict] = []

    async def send(mensaje: dict) -> None:
        enviados.append(mensaje)

    asyncio.run(GuardiaPeticiones(interna)(_scope_websocket({}), _receive_prohibido, send))
    # Cerrar antes de aceptar: el servidor responde 403 y no abre el WebSocket.
    assert enviados == [{"type": "websocket.close", "code": 1008, "reason": ""}]
    assert interna.llamadas == []


def test_websocket_con_token_pasa(token_api):
    interna = AppFalsa()
    scope = _scope_websocket({"authorization": f"Bearer {token_api}"})
    asyncio.run(GuardiaPeticiones(interna)(scope, _receive_prohibido, None))
    assert interna.llamadas == ["websocket"]


# --- exigir_token sin el middleware: la defensa en profundidad funciona sola ---


@pytest.mark.parametrize(
    "authorization", [None, "Bearer token-incorrecto", "Basic dXN1YXJpbzpjbGF2ZQ=="]
)
def test_dependencia_sin_middleware_exige_token(authorization):
    cabeceras = {"Authorization": authorization} if authorization else {}
    with TestClient(_app_sin_guardia()) as cliente:
        respuesta = cliente.get("/invoices", headers=cabeceras)
    assert respuesta.status_code == 401
    assert respuesta.headers["www-authenticate"] == "Bearer"
    assert respuesta.json() == {"detail": "Token de API ausente o no válido"}
    # Solo el middleware cierra la conexión: la dependencia llega con el cuerpo ya leído.
    assert "connection" not in respuesta.headers


def test_dependencia_sin_middleware_deja_pasar_token_valido_y_health(token_api):
    with TestClient(_app_sin_guardia()) as cliente:
        assert cliente.get("/health").status_code == 200
        autorizado = {"Authorization": f"Bearer {token_api}"}
        assert cliente.get("/invoices", headers=autorizado).status_code == 200


def test_dependencia_sin_middleware_en_produccion_sin_token_da_401(monkeypatch):
    monkeypatch.setenv("DS_ENVIRONMENT", "production")
    monkeypatch.setenv("DS_API_TOKEN", "")
    get_settings.cache_clear()
    # Sin `with`: el lifespan no arrancaría en production sin token.
    cliente = TestClient(_app_sin_guardia())
    assert cliente.get("/invoices", headers={"Authorization": "Bearer x"}).status_code == 401
    assert cliente.get("/health").status_code == 200


# --- Integración con TestClient: el flujo completo sigue igual --------------


def test_health_y_documentacion_siguen_publicas():
    with TestClient(create_app()) as cliente:
        assert cliente.get("/health").status_code == 200
        assert cliente.get("/openapi.json").status_code == 200
        assert cliente.get("/docs").status_code == 200


def test_websocket_sin_token_rechazado_por_el_middleware(token_api):
    with TestClient(create_app()) as cliente:
        with pytest.raises(WebSocketDisconnect) as rechazo, cliente.websocket_connect("/ws"):
            pass
        assert rechazo.value.code == 1008
        # Con token pasa el middleware y cierra el router: no hay rutas WebSocket.
        autorizado = {"Authorization": f"Bearer {token_api}"}
        with (
            pytest.raises(WebSocketDisconnect) as cierre,
            cliente.websocket_connect("/ws", headers=autorizado),
        ):
            pass
        assert cierre.value.code == 1000


def test_subida_con_content_length_excesivo_da_413_antes_de_leer(monkeypatch, token_api):
    monkeypatch.setenv("DS_MAX_UPLOAD_MB", "1")
    get_settings.cache_clear()
    grande = b"%PDF-" + b"0" * (3 * 1024 * 1024)
    with TestClient(create_app(), headers={"Authorization": f"Bearer {token_api}"}) as cliente:
        respuesta = cliente.post(
            "/invoices", files={"file": ("grande.pdf", grande, "application/pdf")}
        )
        assert respuesta.status_code == 413
        # Mensaje del middleware, no el de la lectura por trozos de subir_factura.
        assert respuesta.json()["detail"] == "La petición supera el máximo de 1 MB"
        assert cliente.get("/invoices").json()["total"] == 0
