# DocuStruct — Document Intelligence multimodal para facturas españolas

[![ci](https://github.com/jaisato/docustruct/actions/workflows/ci.yml/badge.svg)](https://github.com/jaisato/docustruct/actions/workflows/ci.yml)
[![eval](https://github.com/jaisato/docustruct/actions/workflows/eval.yml/badge.svg)](https://github.com/jaisato/docustruct/actions/workflows/eval.yml)
[![Licencia: MIT](https://img.shields.io/badge/licencia-MIT-green.svg)](LICENSE)
[![Demo HF Space](https://img.shields.io/badge/%F0%9F%A4%97%20Space-Jaisato%2Fdocustruct--demo-yellow)](https://huggingface.co/spaces/Jaisato/docustruct-demo)

## ¿Qué es?

**API de extracción estructurada de facturas españolas con VLM local y mejora
continua.** Un PDF o imagen entra por la API; un VLM (Qwen2.5-VL-3B vía
Ollama/vLLM, API OpenAI-compatible) lo convierte en JSON conforme a un esquema
Pydantic versionado; una capa de **validación determinista** comprueba lo que
un modelo no puede garantizar (checksum real de NIF/CIF/NIE, cuadre de
líneas→bases→cuotas→total con tolerancia en céntimos); un **score de confianza
por campo** decide entre auto-aprobación y **cola de revisión humana**
(UI Gradio); y cada corrección humana se guarda como diff campo a campo para
alimentar el **data flywheel** (dataset → LoRA del VLM → mejora medida).

```mermaid
flowchart LR
  IN[POST /invoices<br/>PDF o imagen] --> ST[(Original<br/>FS local o S3 · RustFS)]
  IN --> Q[(Cola RQ / Redis)]
  Q --> PRE[Preproceso<br/>pypdfium2 · lado mayor 1280px]
  PRE --> VLM[VLM local Qwen2.5-VL-3B<br/>API OpenAI-compatible<br/>JSON Schema + reintentos con feedback]
  PRE -.fallback TODO.-> OCR[pytesseract + LLM texto]
  VLM --> VAL[Validación determinista<br/>NIF/CIF/NIE checksum<br/>cuadre IVA 21/10/4/0]
  VAL --> CONF[Confianza por campo<br/>reglas + self-consistency]
  CONF -->|auto_approve| DB[(PostgreSQL<br/>invoices · extractions)]
  CONF -->|review| REV[UI Gradio<br/>imagen + JSON editable]
  REV -->|aprobar/corregir| DB
  REV --> CORR[(corrections<br/>diff campo a campo)]
  CORR -.dataset LoRA TODO.-> VLM
  DB --> HOOK[Webhook opcional]
  GOLD[evals/golden<br/>5 facturas sintéticas] -.eval F1 por campo<br/>gate CI.-> VLM
```

## Arquitectura y decisiones

| Pieza | Elección | Por qué |
|---|---|---|
| Extracción | **VLM-first** con salida guiada por esquema + parseo robusto con reintentos | Las facturas son *layout*: el VLM ve tablas que un OCR aplana. [ADR-0001](docs/adr/0001-vlm-guided-json-vs-ocr-llm.md) |
| Backend VLM | API **OpenAI-compatible** (Ollama `qwen2.5vl:3b` en dev; vLLM con `guided_json` en prod) | Mismo cliente, distinta URL; `DS_VLM_USAR_JSON_SCHEMA=true` activa `response_format: json_schema` |
| Confianza | **Reglas deterministas + self-consistency** (2 pasadas), sin logprobs | Reproducible, explicable, agnóstica del backend. [ADR-0002](docs/adr/0002-confianza-self-consistency-reglas.md) |
| HITL | Cola `needs_review` + UI Gradio + diffs en tabla `corrections` | Solo se revisa lo dudoso; la revisión produce dataset. [ADR-0003](docs/adr/0003-data-flywheel.md) |
| Validación | Algoritmos **reales** de DNI/NIE/CIF (módulo 23, suma pares/impares) y cuadre contable `Decimal` | Un checksum no alucina: es la red de seguridad bajo el modelo |
| Datos | Generador **sintético** de facturas españolas (Faker es_ES + NIF/CIF válidos por construcción, IVAs mixtos, cuadre exacto) | Arranque en frío sin datos reales y golden set versionado |
| Infra | FastAPI + RQ/Redis + SQLAlchemy (SQLite→PostgreSQL) + almacén S3 opcional (RustFS), todo Compose | El mismo código en portátil y VPS. RustFS en lugar de MinIO: [ADR-0004](docs/adr/0004-rustfs-en-lugar-de-minio.md) |

Rutas del backend VLM documentadas:

- **Ollama (por defecto)**: `DS_VLM_BASE_URL=http://host.docker.internal:11434/v1`,
  `ollama pull qwen2.5vl:3b`. Estructura garantizada por prompt + reintentos
  (y *structured outputs* de Ollama si activas el flag).
- **vLLM (producción GPU)**: `vllm serve Qwen/Qwen2.5-VL-3B-Instruct-AWQ
  --max-model-len 8192`, `DS_VLM_BASE_URL=http://localhost:8000/v1` y
  `DS_VLM_USAR_JSON_SCHEMA=true` → el servidor fuerza el JSON contra el
  esquema (`guided_json` con outlines/xgrammar).

## Requisitos

- Python **3.12**
- Docker + Docker Compose (stack completo) — en WSL2 con
  `nvidia-container-toolkit` si quieres el perfil `gpu`
- Para extraer de verdad: **Ollama** con `qwen2.5vl:3b` (~3,2 GB) u otro
  backend OpenAI-compatible con visión. GPU de 8 GB sobrada; también corre en
  CPU (lento)
- Los tests, el generador sintético y la evaluación **no necesitan GPU ni red**

## Puesta en marcha local paso a paso

```bash
# 1) Clonar y preparar entorno
git clone https://github.com/jaisato/docustruct && cd docustruct
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,ui]"
cp .env.example .env            # claves de desarrollo: cámbialas fuera de tu máquina

# 2) Backend VLM (en el host)
ollama pull qwen2.5vl:3b        # una vez

# 3) Opción A — todo en Docker (api 8040, worker, redis 6380, postgres 5435,
#    rustfs 9002/9003, review-ui 7861, solo en 127.0.0.1; Ollama del host vía
#    host-gateway)
make up
# con Ollama en contenedor GPU:  make up-gpu  y  DS_VLM_BASE_URL=http://ollama:11434/v1

# 3') Opción B — sin Docker (SQLite + cola inline, ideal para probar;
#     la API y la UI leen DS_API_TOKEN de .env)
DS_QUEUE_INLINE=true uvicorn docustruct.api.app:app --port 8040
# en otra terminal:
DS_API_URL=http://localhost:8040 docustruct-review   # UI en :7861

# 4) Comprobación
curl -s localhost:8040/health
```

## Cómo probarlo

**Tests automatizados** (sin VLM, sin red, sin GPU):

```bash
make test    # pytest: NIF/CIF exhaustivo, cuadres, generador, F1, parser, confianza, API
make lint    # ruff
```

El backend S3 tiene además una prueba de integración contra un almacén real,
que se salta salvo que `DS_TEST_S3_ENDPOINT` apunte a uno; toma las
credenciales del `.env`, como la aplicación:

```bash
pip install -e ".[dev,s3]"
docker compose up -d --wait rustfs
DS_TEST_S3_ENDPOINT=http://localhost:9002 pytest tests/test_storage_s3.py
```

**Flujo manual completo** (generar sintéticas → extraer → revisar):

```bash
# 1) Generar 20 facturas sintéticas (PDF + JSON ground truth)
make synth                      # data/synth/factura_0001.{pdf,json} ...

# 2) Subir una a la API (con el stack levantado). Todo salvo /health exige
#    el token de DS_API_TOKEN (el de tu .env)
AUTH="Authorization: Bearer $(grep '^DS_API_TOKEN=' .env | cut -d= -f2-)"
curl -s -H "$AUTH" -F "file=@data/synth/factura_0001.pdf;type=application/pdf" \
     localhost:8040/invoices | tee /tmp/resp.json
ID=$(python -c "import json;print(json.load(open('/tmp/resp.json'))['id'])")

# 3) Consultar resultado, validación y confianza
curl -s -H "$AUTH" localhost:8040/invoices/$ID | python -m json.tool
curl -s -H "$AUTH" "localhost:8040/invoices?estado=needs_review" | python -m json.tool

# 4) Revisar lo dudoso en la UI (http://localhost:7861): cargar el id,
#    editar el JSON y "Guardar corrección" (el diff queda en `corrections`),
#    o aprobar vía API:
curl -s -H "$AUTH" -X POST localhost:8040/invoices/$ID/review \
     -H 'Content-Type: application/json' -d '{"aprobar": true}'

# 5) Exportar el libro registro contable (solo facturas verificadas: estados
#    auto_approved, approved y corrected; `estado=` restringe a uno de ellos) en
#    JSON con totales por divisa ISO-4217 o CSV descargable. Paginado con
#    limit (<= 500) y offset; los filtros se aplican antes de paginar. El JSON
#    lleva has_more y total_disponible (en CSV, las cabeceras X-Has-More y
#    X-Total-Disponible) y los totales son los de la página devuelta. La UI
#    Gradio encadena las páginas y suma los totales por su cuenta.
curl -s -H "$AUTH" "localhost:8040/exports/accounting?moneda=EUR&limit=200&offset=0" | python -m json.tool
curl -s -D - -H "$AUTH" "localhost:8040/exports/accounting?formato=csv&moneda=EUR"
```

## Configuración

Variables de entorno con prefijo `DS_` (referencia completa en
[.env.example](.env.example)):

| Variable | Por defecto | Descripción |
|---|---|---|
| `DS_API_TOKEN` | — | Token Bearer exigido en todos los endpoints salvo `/health` |
| `DS_ENVIRONMENT` | `dev` (`production` en la imagen Docker y en compose) | En `production` la API no arranca sin `DS_API_TOKEN`; en `dev` solo avisa |
| `DS_VLM_BASE_URL` | `http://host.docker.internal:11434/v1` | Endpoint OpenAI-compatible del VLM |
| `DS_VLM_MODEL` | `qwen2.5vl:3b` | Modelo multimodal |
| `DS_VLM_USAR_JSON_SCHEMA` | `false` | Enviar `response_format: json_schema` (vLLM/Ollama modernos) |
| `DS_VLM_MAX_REINTENTOS` | `2` | Reintentos con feedback del error de validación |
| `DS_SELF_CONSISTENCY` | `false` | Segunda pasada y acuerdo como señal de confianza (si la segunda pasada falla, la factura no se pierde: va a revisión) |
| `DS_UMBRAL_AUTO_APROBACION` | `0.85` | Score global mínimo para auto-aprobar |
| `DS_TOLERANCIA_CENTIMOS` | `2` | Tolerancia del cuadre contable |
| `DS_DATABASE_URL` | `sqlite:///./data/docustruct.db` | SQLAlchemy (PostgreSQL en compose) |
| `DS_MAX_UPLOAD_MB` | `20` | Tamaño máximo de cada documento subido (413 si se supera) |
| `DS_REDIS_URL` / `DS_QUEUE_INLINE` | `redis://localhost:6380/0` / `false` | Cola RQ o ejecución inline |
| `DS_STORAGE_BACKEND` | `local` (`s3` en compose) | `local` o `s3`: cualquier almacén compatible con S3, como el RustFS de compose (extra `[s3]`). `minio`, el valor anterior, sigue valiendo como alias de `s3`, pero está obsoleto y avisa en el log |
| `DS_S3_ENDPOINT` / `DS_S3_BUCKET` | `http://localhost:9002` / `docustruct` | Endpoint y bucket del almacén S3 (en compose, el servicio `rustfs`) |
| `DS_S3_ACCESS_KEY` / `DS_S3_SECRET_KEY` | — | Credenciales del almacén S3, sin valor por defecto: con `DS_STORAGE_BACKEND=s3` son obligatorias y la aplicación no arranca sin ellas (una vacía cuenta como ausente). Compose las toma de `RUSTFS_ACCESS_KEY` / `RUSTFS_SECRET_KEY` |
| `DS_S3_CONNECT_TIMEOUT_SECONDS` / `DS_S3_READ_TIMEOUT_SECONDS` / `DS_S3_MAX_ATTEMPTS` | `3` / `10` / `3` | Tiempos de espera del cliente S3 (segundos) e intentos en total, el primero incluido: acotan cuánto tarda el 503 con el almacén caído (por defecto, 9 s más la espera entre reintentos, < 3 s, si el endpoint no responde) |
| `DS_WEBHOOK_URL` | — | POST con el resultado al terminar cada factura (si falla, el log solo nombra el esquema y el host: la URL puede llevar el token) |
| `DS_MAX_LADO_IMAGEN` / `DS_MAX_PAGINAS_PDF` | `1280` / `5` | Preproceso |

`docker compose` exige además estas variables en `.env`, sin valor por
defecto: si falta alguna, no arranca. `.env.example` trae valores de
desarrollo; en cualquier otro entorno usa claves propias solo alfanuméricas
(`openssl rand -hex 32`), porque van dentro de URLs.

| Variable | Uso |
|---|---|
| `DS_API_TOKEN` | Token de la API; compose también se lo pasa a la UI de revisión |
| `REDIS_PASSWORD` | `requirepass` de Redis (API, worker y healthcheck) |
| `POSTGRES_PASSWORD` | Contraseña del usuario `docustruct` de PostgreSQL |
| `RUSTFS_ACCESS_KEY` / `RUSTFS_SECRET_KEY` | Credenciales de RustFS (también las usa la API). Si faltan, compose lee `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD`: un `.env` anterior sigue valiendo. Sin ninguna, RustFS se niega a arrancar, y con él la API y el worker |
| `API_BIND_ADDRESS` / `REVIEW_UI_BIND_ADDRESS` | Interfaz del host para la API (8040) y la UI (7861); por defecto `127.0.0.1` |
| `IMAGE_TAG` | Etiqueta de `ghcr.io/jaisato/docustruct` para `api`, `worker` y `review-ui`; por defecto `latest`. En el VPS la exporta cada despliegue: no la fijes en su `.env` (ver [Despliegue a producción](#despliegue-a-producción)) |

Redis, PostgreSQL, RustFS y Ollama solo se publican en `127.0.0.1`. La UI de
revisión no tiene login propio: no la expongas sin un proxy con autenticación.

**Almacén de originales (RustFS).** En compose los originales van a RustFS
(`rustfs/rustfs:1.0.4`), compatible con S3, que sustituye a MinIO porque este
ya no se puede descargar ([ADR-0004](docs/adr/0004-rustfs-en-lugar-de-minio.md)).
La API S3 queda en `127.0.0.1:9002` y la consola web en
<http://127.0.0.1:9003/rustfs/console/>, con las credenciales del `.env`; el
bucket (`DS_S3_BUCKET`) lo crea la aplicación con la primera subida. RustFS no
lee el formato en disco de MinIO: guarda en el volumen `rustfsdata`, y lo que
hubiera en el antiguo `docustruct_miniodata` no aparece. Si tenías el stack
levantado con MinIO, su contenedor queda huérfano y retiene los puertos
9002/9003: `docker compose up -d --remove-orphans` lo quita (su volumen no) y
arranca RustFS. Si necesitas algún original de MinIO, descárgalo con un cliente
S3 antes de quitar ese contenedor y súbelo después a RustFS; si eran datos de
desarrollo, borra el volumen antiguo a mano cuando quieras:
`docker volume rm docustruct_miniodata`.

**Almacén S3 externo (AWS S3 u otro compatible).** El backend `s3` vale para
cualquier almacén compatible: `DS_S3_ENDPOINT` (en AWS, el de la región, p. ej.
`https://s3.eu-south-2.amazonaws.com`), `DS_S3_BUCKET` y las credenciales
(`DS_S3_ACCESS_KEY` y `DS_S3_SECRET_KEY`, obligatorias: no hay valor por
defecto). La aplicación hace `HeadBucket` antes de cada subida (y `CreateBucket` si responde
404), `PutObject`, `GetObject` y, si la base de datos falla justo después de
subir, `DeleteObject` del original huérfano. En AWS el usuario del bucket
necesita como mínimo esta política. `s3:ListBucket` no es opcional: sin él
`HeadBucket` responde 403 y ninguna subida pasa, y el `GetObject` de un objeto
que no existe llega también como 403 `AccessDenied` en lugar de 404
`NoSuchKey`, así que `GET /invoices/{id}/file` respondería 503 (almacén no
disponible) en vez de 404 (original que falta). `s3:CreateBucket` solo hace
falta si la aplicación debe crear el bucket; lo normal es crearlo antes y no
darle ese permiso.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "Bucket",
      "Effect": "Allow",
      "Action": ["s3:ListBucket"],
      "Resource": "arn:aws:s3:::docustruct"
    },
    {
      "Sid": "Objetos",
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
      "Resource": "arn:aws:s3:::docustruct/*"
    }
  ]
}
```

El RustFS del compose se usa con sus credenciales raíz, que tienen todos los
permisos, así que allí un objeto que falta llega siempre como `NoSuchKey` y la
API responde 404; la distinción solo se pierde con una política restringida
como la de AWS. La API no lo comprueba en cada lectura (sería una petición más
al almacén por cada original servido): si con AWS ves 503 donde esperabas 404,
revisa primero `s3:ListBucket`.

**Autenticación de la API.** Todos los endpoints salvo `/health` exigen
`Authorization: Bearer <DS_API_TOKEN>` y responden 401 si falta o no coincide
(comparación en tiempo constante). La comprobación la hace un middleware ASGI
con solo las cabeceras, antes de leer el cuerpo: una subida sin token recibe el
401 sin que la aplicación lea ni guarde nada del fichero, y la respuesta lleva
`Connection: close` para que uvicorn cierre la conexión en vez de seguir
recibiendo (y descartando) el resto del cuerpo anunciado. Con
`Expect: 100-continue`, como hace curl con los cuerpos grandes, el cliente ni
siquiera lo envía. La dependencia de FastAPI repite la comprobación como
defensa en profundidad. La UI de revisión y el Space envían el token si tienen
`DS_API_TOKEN` en su entorno. Sin token configurado, con
`DS_ENVIRONMENT=production` (el valor que fija compose) la API no arranca; en
`dev` avisa en el log y deja pasar las peticiones.

El esquema de la factura está versionado en
[`schemas/factura.schema.json`](schemas/factura.schema.json)
(`SCHEMA_VERSION`, regenerable con `make schema`).

## Evaluación (F1 por campo)

El evaluador `docustruct-eval` compara predicciones contra gold JSONs:
campos escalares normalizados (fechas ISO/españolas, NIF, importes `Decimal`)
y **matching de líneas por (descripción, importe)**; reporta
precisión/recall/F1 por campo, micro y macro, en tabla markdown, y **falla con
código 2 si el micro-F1 no llega al umbral** (gate de CI).

```bash
# Sanidad del harness (sin modelo): predicción = gold => F1 = 1.0
make eval-selfcheck

# Evaluación real con el VLM (requiere Ollama):
make extract-golden   # escribe data/preds/*.json con el VLM
make eval             # tabla F1 + gate micro-F1 >= 0.85
```

Salida (self-check sobre `evals/golden`, 5 documentos):

| Campo | Precisión | Recall | F1 |
|---|---:|---:|---:|
| emisor.nif / receptor.nif | 1.000 | 1.000 | 1.000 |
| lineas (+ cantidad/precio/tipo) | 1.000 | 1.000 | 1.000 |
| total / fechas / numero_factura | 1.000 | 1.000 | 1.000 |
| **micro** | **1.000** | **1.000** | **1.000** |

El golden set del repo son 5 facturas sintéticas deterministas
(`make golden` las regenera con semilla fija). TODO(jairo): ampliarlo a ~150
documentos reales anonimizados + subconjuntos de FATURA/SROIE/CORD.

## Despliegue a producción

**VPS (Hetzner/OVH, sin GPU):** el stack Compose completo se despliega tal
cual; la inferencia se resuelve apuntando `DS_VLM_BASE_URL` a (a) un vLLM/Ollama
en tu máquina con GPU expuesto por túnel/VPN (patrón "GPU en el borde"), o
(b) un proveedor API con visión OpenAI-compatible. Pon la API tras
Caddy/Traefik con TLS antes de exponerla (la autenticación ya la hace la API
con el token Bearer).

*Imagen.* `api`, `worker` y `review-ui` usan la misma imagen,
`ghcr.io/jaisato/docustruct:${IMAGE_TAG:-latest}`. En local `make up`
(`docker compose up --build`) la construye con ese nombre a partir del
`Dockerfile`; en el VPS no hay código fuente y `docker compose pull` descarga
la que publicó `docker.yml`. Dentro hay dos entornos: `/opt/venv` (API y
worker, sin gradio) y `/opt/venv-ui` (UI de revisión, con gradio), los dos con
Pillow 13 (`pillow>=13` y, para la UI, `gradio>=6.32`, la primera que lo
admite); `python -m docustruct.review.app` salta solo al segundo. La imagen trae `DS_ENVIRONMENT=production`, así
que la API no arranca sin `DS_API_TOKEN`; para probarla en local sin token,
pásale `dev`:
`docker run --rm -p 127.0.0.1:8040:8040 -e DS_ENVIRONMENT=dev ghcr.io/jaisato/docustruct:latest`.

`IMAGE_TAG` es la versión sin la `v` del tag (`v1.2.0` → `1.2.0`) y la exporta
cada despliegue. No la fijes en `/opt/docustruct/.env`: un `docker compose up`
a mano volvería a esa versión aunque después se haya desplegado otra. Sin
`IMAGE_TAG`, en cambio, usaría `latest`, que tampoco es por fuerza la
desplegada (no sigue a un rollback ni a un despliegue manual). Para operar a
mano en el VPS, exporta la versión que está en marcha, que la imagen lleva en
una etiqueta OCI:

```bash
cd /opt/docustruct
export IMAGE_TAG="$(docker inspect -f '{{index .Config.Labels "org.opencontainers.image.version"}}' docustruct-api-1)"
docker compose up -d
```

*Flujo.* Con cada tag `v*`, `docker.yml` construye y publica la imagen
(`:<version>`, y `:latest` si la versión es estable) y a continuación llama al
workflow reutilizable
[`jaisato/.github/.github/workflows/deploy-vps.yml`](https://github.com/jaisato/.github#deploy-vps),
que entra por SSH (ssh nativo, huella del servidor verificada), hace
`docker compose pull && up -d` de `api`, `worker` y `review-ui` en
`/opt/docustruct` (compose arranca además las dependencias que estén paradas,
pero Redis, PostgreSQL y RustFS no cambian de imagen), consulta
`http://localhost:8040/health` desde el propio VPS con reintentos y, si no
responde, vuelve a la imagen anterior y falla el job. Esa comprobación solo
mira la API: si el worker o la UI no arrancan, el despliegue se da por bueno,
así que revisa `docker compose ps` tras cada versión. Una pre-release
(`v1.3.0-rc.1`) se publica como `:1.3.0-rc.1`, pero ni mueve `:latest` ni se
despliega sola. A mano, *Actions → docker → Run workflow*, con *Use workflow
from* en un tag `v*` (el environment `production` solo admite tags, ver más
abajo) y la etiqueta en `tag`, despliega una ya publicada sin reconstruirla:
así se prueba una pre-release o se vuelve a una versión anterior.

*Preparar el VPS (una vez).* Crear `/opt/docustruct` con el `compose.yaml` del
repo y un `.env` con claves propias para las variables obligatorias de compose,
`DS_API_TOKEN` incluido, y sin `IMAGE_TAG`. El paquete de GHCR es privado (lo
es por defecto en un repositorio privado), así que el usuario de `DEPLOY_USER`
tiene que hacer `docker login ghcr.io` una vez con un token clásico (GHCR no
admite los *fine-grained*) con el scope `read:packages`:
`echo "$PAT" | docker login ghcr.io -u <usuario-de-github> --password-stdin`.
Sin ese login, `docker compose pull` falla con `denied` y el despliegue se
aborta. PostgreSQL solo aplica
`POSTGRES_PASSWORD` al crear el volumen: si `pgdata` ya existe, cambia antes la
clave del usuario
(`docker compose exec postgres psql -U docustruct -c "ALTER USER docustruct PASSWORD '...'"`).

El proxy debe limitar también el tamaño del cuerpo, además de la API: la API
responde 413 sin leer nada si `Content-Length` supera el límite y, si no lo
anuncia (`chunked`), en cuanto lo recibido lo supera, pero el proxy corta antes
y evita que una conexión lenta ocupe el enlace. `DS_MAX_UPLOAD_MB` se mide en
MiB y la API admite además 1 MiB de envoltura multipart; con el valor por
defecto (20), Caddy queda así:

```caddyfile
# /etc/caddy/Caddyfile — TLS automático; max_size = DS_MAX_UPLOAD_MB + 1 MiB
docustruct.example.com {
    request_body {
        max_size 21MiB
    }
    reverse_proxy 127.0.0.1:8040
}
```

(En Traefik, el equivalente es el middleware `buffering` con
`maxRequestBodyBytes: 22020096`.)

**Hugging Face Space (demo pública):** `deploy-hf.yml` sincroniza `space/` con
el Space **Jaisato/docustruct-demo** (Gradio, CPU): ejemplos del golden set
precargados y, si defines `DS_API_URL` y `DS_API_TOKEN` en los Secrets del
Space, extracción en vivo contra tu API externa.

Secrets necesarios en GitHub (los `DEPLOY_*` sustituyen a los antiguos
`VPS_HOST`, `VPS_USER` y `VPS_SSH_KEY`; sin los cuatro el despliegue falla
antes de conectar):

| Secret | Dónde (workflow) | Uso |
|---|---|---|
| `DEPLOY_HOST` | environment `production` (docker, deploy) | IP/dominio del VPS |
| `DEPLOY_USER` | environment `production` (docker, deploy) | Usuario SSH con acceso a `/opt/docustruct` y a Docker (y con el `docker login ghcr.io` hecho) |
| `DEPLOY_SSH_KEY` | environment `production` (docker, deploy) | Clave privada OpenSSH sin passphrase (deploy key) |
| `DEPLOY_HOST_KEY` | environment `production` (docker, deploy) | Huella del servidor, obligatoria: salida de `ssh-keyscan -t ed25519 <host>` (con otro puerto, `ssh-keyscan -p PUERTO`). No hay `ssh-keyscan` de respaldo en el workflow |
| `HF_TOKEN` | repositorio (deploy-hf) | Token *write* de Hugging Face (cuenta Jaisato) |
| `GITHUB_TOKEN` | automático (docker, build-push) | Push a GHCR |

Crea el environment `production` antes del primer tag (*Settings →
Environments*): en *Deployment branches and tags*, *Selected branches and
tags* con una regla de tag `v*`, y los cuatro `DEPLOY_*` como secretos del
environment, no del repositorio. Así solo un job de ese environment lanzado
desde un tag `v*` lee la clave del VPS; un workflow de una rama o de una PR,
no. En un repositorio privado con GitHub Pro el environment no admite
revisores obligatorios ni temporizador (solo en repositorios públicos o con
GitHub Enterprise): la barrera es la regla de tags. Si no lo creas, GitHub lo
crea en el primer despliegue sin ninguna regla.

Y en el Space (opcionales): `DS_API_URL` y `DS_API_TOKEN`, con el mismo token
que la API.

## CI/CD

| Workflow | Disparador | Qué hace |
|---|---|---|
| [`ci.yml`](.github/workflows/ci.yml) | push a master / PR | [`python-ci`](https://github.com/jaisato/.github#python-ci) reutilizable: ruff + pytest (3.12) + build de validación de la imagen sin push. Job propio: sanidad del evaluador (F1=1.0 con pred=gold), actionlint, hadolint y `docker compose config` con variables de ejemplo |
| [`eval.yml`](.github/workflows/eval.yml) | manual | En runner **self-hosted GPU**: extrae `evals/golden` con Ollama real y aplica el gate micro-F1 ≥ 0.85 |
| [`docker.yml`](.github/workflows/docker.yml) | tag `v*` / manual | buildx → GHCR `ghcr.io/jaisato/docustruct:<version>` (y `:latest` si es estable); si es estable, [`deploy-vps`](https://github.com/jaisato/.github#deploy-vps) reutilizable: SSH al VPS, `compose pull && up -d` de la aplicación, `/health` con reintentos y rollback. A mano (desde un tag) despliega una etiqueta ya publicada |
| [`deploy-hf.yml`](.github/workflows/deploy-hf.yml) | tag `v*` / manual | Sube `space/` + ejemplos al Space de HF |

Las acciones de terceros van ancladas al SHA del commit con la versión en un
comentario al lado; [`dependabot.yml`](.github/dependabot.yml) las actualiza
cada semana. Los workflows reutilizables se invocan por `@main` de
[`jaisato/.github`](https://github.com/jaisato/.github).

Alta del runner self-hosted (WSL2 + GPU): GitHub → Settings → Actions →
Runners → New self-hosted runner, etiquetas `self-hosted, gpu`, con Ollama
instalado y `qwen2.5vl:3b` descargado. Con el runner ya dado de alta se puede
reactivar la ejecución nocturna descomentando el `schedule` de `eval.yml`.

## Puntos de extensión

Todos marcados en el código con `TODO(jairo)`:

- **LoRA del VLM** con las correcciones humanas (`training/lora_vlm.py`,
  esqueleto Unsloth vision documentado) y evaluación before/after.
- **Self-consistency n>2** y logprobs por campo cuando el backend los exponga.
- **Deskew/rotación** en el preproceso (facturas escaneadas torcidas).
- **Clasificador de tipo de documento** (`preprocess/classifier.py`) para
  enrutar tickets/nóminas/formularios a otros esquemas.
- **Sintéticas "bonitas"** con plantillas HTML + weasyprint (diversidad visual).
- **Intake por email** (IMAP con adjuntos) y carpeta vigilada.
- **Exports contables** (CSV/FacturaE) y webhooks firmados.
- **OCR fallback funcional** (`extract/ocr_fallback.py`).

## Estructura

```text
docustruct/
├── compose.yaml                  # api 8040 · worker · redis 6380 · postgres 5435 · rustfs 9002/9003 · review-ui 7861 · [gpu] ollama
├── Dockerfile                    # multi-stage, usuario no root
├── Makefile                      # up/down/test/lint/synth/eval/demo/schema
├── schemas/factura.schema.json   # JSON Schema versionado (generado)
├── src/docustruct/
│   ├── schemas/                  # factura.py (Pydantic + esquema para VLM), export.py
│   ├── validate/                 # nif.py (DNI/NIE/CIF reales), totals.py, rules.py
│   ├── extract/                  # vlm.py, parsing.py, confidence.py, ocr_fallback.py
│   ├── preprocess/               # pdf.py (pypdfium2), images.py, classifier.py (stub)
│   ├── intake/                   # storage.py, queue.py (RQ), jobs.py, webhooks.py
│   ├── api/                      # app.py (FastAPI), diff.py
│   ├── db/                       # models.py (invoices/extractions/corrections)
│   ├── review/                   # app.py (UI Gradio de revisión)
│   ├── synth/                    # generator.py (Faker es_ES), render.py (fpdf2)
│   ├── training/                 # eval_field_f1.py (funcional), lora_vlm.py (esqueleto)
│   └── prompts/extract_factura.md
├── evals/golden/                 # 5 facturas sintéticas (pdf+json) — golden set inicial
├── scripts/extraer_golden.py     # golden -> predicciones con el VLM real
├── space/                        # demo Gradio para HF Spaces
├── tests/                        # 40+ tests sin red/GPU
├── docs/adr/                     # 0001 VLM vs OCR · 0002 confianza · 0003 flywheel · 0004 RustFS
└── .github/workflows/            # ci · eval · docker (GHCR + deploy VPS) · deploy-hf
```

## Licencia

[MIT](LICENSE) © 2026 Jairo Sarabia

### Nombres de archivo y almacenamiento

La subida conserva únicamente el nombre final del archivo, tanto si el cliente
envía una ruta POSIX como Windows. Se rechazan nombres vacíos o especiales.
El almacenamiento local comprueba que las claves resueltas permanezcan dentro de
`DS_STORAGE_DIR`, incluidos enlaces simbólicos, tanto al guardar como al leer.
Los archivos normales mantienen sus claves `invoice_id/nombre`. El original se
escribe en un temporal del mismo directorio y se renombra encima, así que nunca
hay un original a medias bajo su nombre; si la escritura falla (disco lleno,
permisos), no queda ni el temporal ni el directorio de la factura.

El tipo del documento se detecta por su contenido (firma inicial): se aceptan
PDF, PNG, JPEG, WebP y TIFF, y cualquier otra cosa se rechaza con 415 aunque el
cliente declare otro MIME o extensión. Se guarda el MIME detectado, no el
declarado. El tamaño se limita en dos capas. El middleware acota el cuerpo de
cualquier petición, `DS_MAX_UPLOAD_MB` más 1 MiB de envoltura multipart en
`POST /invoices` y 1 MiB en el resto (el único otro cuerpo es el JSON de la
revisión): responde 413 sin leer nada si `Content-Length` supera el límite y,
si no lo anuncia (`chunked`) o no coincide con lo que llega, en cuanto lo
recibido lo supera. Después, `subir_factura` comprueba el tamaño exacto del
fichero y responde 413 si pasa de `DS_MAX_UPLOAD_MB`.
`GET /invoices/{id}/file` sirve el original siempre como adjunto
(`Content-Disposition: attachment`) y con `X-Content-Type-Options: nosniff`.
Si el original no está en el almacén (fichero borrado del disco u objeto que
falta en S3: `NoSuchKey` o 404), responde 404. Si lo que falla es el almacén
(credenciales, bucket inexistente, conexión, permisos o E/S del disco), responde
503 `Almacén de originales no disponible`: el original puede seguir existiendo.
En AWS S3 la distinción exige `s3:ListBucket` (sin él, un objeto que falta llega
como 403 `AccessDenied` y da 503): ver «Almacén S3 externo» en
[Configuración](#configuración).
En los dos casos el log identifica la factura por su id, sin la clave del objeto
(lleva el nombre del fichero), el endpoint ni las credenciales. Con el backend
S3 el cliente espera `DS_S3_CONNECT_TIMEOUT_SECONDS` por conexión y
`DS_S3_READ_TIMEOUT_SECONDS` por lectura y hace `DS_S3_MAX_ATTEMPTS` intentos en
total (modo `standard` de botocore, con espera exponencial aleatoria entre
intentos), así que el 503 llega en segundos: con los valores por defecto, en
menos de 12 s si el endpoint no responde y en menos de 3 s si rechaza la
conexión, frente a los minutos de los valores por defecto de boto3.
`POST /invoices` guarda primero el original y solo después la fila de la
factura, en una sola confirmación: si el almacén falla responde 503 con el
mismo detalle y no queda factura, ni objeto, ni trabajo encolado (antes
respondía 500 y dejaba una factura en `received` sin `storage_key`), así que
toda factura guardada tiene `storage_key`. Si lo que falla es la base de datos
después de subir el original, la API lo borra del almacén antes de responder
500. Si la subida a S3 falla después de enviar el objeto (respuesta perdida o
tiempo de espera agotado en el último reintento), el almacén puede haberlo
guardado: la API intenta borrar la clave antes de responder 503, para no dejar
originales huérfanos que cada reintento del cliente multiplicaría.
Si lo que no está disponible al encolar es la cola de trabajos (Redis caído o
cargando el dataset, credenciales rechazadas, tiempo de espera agotado), la fila
ya está confirmada pero nadie la procesaría (no hay reencolado): la API la
borra, borra el original (mejor esfuerzo) y responde 503 `Cola de procesamiento
no disponible`, para que el cliente repita la subida entera; antes respondía 500
y la factura se quedaba en `received` con su `storage_key` y sin trabajo. Eso
solo cuando el fallo es anterior al envío del trabajo (un `PING` previo, que
abre la conexión y autentica, no pasa). Si el `enqueue` se envió y Redis no
respondió (conexión cortada, tiempo de espera agotado), el trabajo puede existir
y un worker puede estar ya procesando la factura: la API no borra nada, deja la
factura en `failed` con el motivo en `error` (solo si sigue en `received`: si un
worker ya la ha tomado no le pisa el estado, y si el trabajo llega después el
propio job la saca de `failed`) y responde el mismo 503; si no cambia de estado,
hay que volver a subirla. Con `DS_QUEUE_INLINE=true` no hay cola y nada cambia.
El worker del compose arranca con `--worker-class
docustruct.intake.worker.WorkerDocuStruct`: si el proceso que ejecuta un job
muere sin terminarlo (memoria agotada con un PDF enorme, SIGKILL al agotar el
tiempo del job en código nativo), RQ lo mueve a fallidos sin ejecutar nada del
job, y la factura se quedaba en `processing` para siempre; ese worker la deja
en `failed` con el motivo y avisa al webhook. Un `rq worker` lanzado a mano
debe usar la misma clase.
Las llamadas al almacén y el encolado (o el trabajo inline) son síncronos y la
API los ejecuta en el pool de hilos de Starlette: una subida que espere a un
almacén lento, hasta los tiempos de `DS_S3_*`, no detiene el bucle de eventos
ni las demás peticiones. Como con la cola inline dos subidas pueden procesarse
a la vez en hilos distintos, y PDFium no admite llamadas simultáneas desde
varios hilos, `pdf_a_imagenes` las serializa con un candado único del proceso.
