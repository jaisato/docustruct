# ADR-0004 — RustFS como almacén S3 del compose, en lugar de MinIO

- **Estado**: aceptada
- **Fecha**: 2026-11-03

## Contexto

Con `DS_STORAGE_BACKEND=minio` los originales se guardan en un almacén S3, y el
compose levantaba `minio/minio:latest`. MinIO ya no se puede descargar: el
repositorio `github.com/minio/minio` está archivado, Docker Hub responde 404
para `minio/minio` (y para `minio/mc`) y quay.io no admite descargas anónimas.
En una máquina sin la imagen en caché, `docker compose up` falla.

La aplicación solo habla S3 a través de boto3 (`intake/storage.py`: crea el
bucket si falta, `put_object` y `get_object`). El SDK de MinIO estaba en el
extra `[s3]`, pero no se importaba en ningún sitio. Vale cualquier almacén
compatible con S3 que se pueda levantar en un contenedor.

## Decisión

El servicio `minio` del compose pasa a ser `rustfs`, con `rustfs/rustfs:1.0.4`
(publicada el 25-10-2026):

- **Compatible con S3**: funciona con boto3 tal como lo usa la aplicación
  (crear y consultar el bucket, subir y leer objetos con claves unicode, firma
  v4), comprobado con `tests/test_storage_s3.py`, que es opcional y se salta
  sin un endpoint.
- **Apache-2.0**, frente a la AGPL-3.0 de MinIO.
- **Consola web**, como MinIO: `http://127.0.0.1:9003/rustfs/console/`.
- **Lo más parecido a MinIO**: un solo proceso, datos en `/data`, credenciales
  en dos variables de entorno, API S3 en el 9000, consola en el 9001 y
  endpoints de salud HTTP. El cambio en el compose es casi uno a uno y el
  código de la aplicación no cambia.

La versión va fijada, no `latest`: el almacén guarda los datos en su propio
formato en disco y cambiar de versión debe ser una decisión explícita.

Se descarta **SeaweedFS** (`chrislusf/seaweedfs`, también Apache-2.0 y
compatible con S3). Es un sistema de ficheros distribuido en el que S3 es una
pasarela más sobre master, volúmenes y filer (`weed mini` o `weed server -s3`
los arrancan juntos en un proceso, cada uno con su puerto), y sus credenciales
S3 se configuran aparte, con un fichero JSON de identidades o desde su UI de
administración (`weed s3` sin ese fichero acepta cualquier clave). El cambio
habría sido mayor para el mismo resultado.

Los nombres de la configuración se conservan:

- Las variables de la aplicación (`DS_STORAGE_BACKEND=minio`, `DS_S3_*`) no
  cambian, para no romper ninguna configuración existente; `minio` queda como
  nombre histórico del backend S3 (después llegó el valor neutral `s3`: ver
  Consecuencias).
- Las credenciales del host pasan a `RUSTFS_ACCESS_KEY` y `RUSTFS_SECRET_KEY`.
  Si faltan, compose lee `MINIO_ROOT_USER` y `MINIO_ROOT_PASSWORD`, así que un
  `.env` anterior sigue valiendo. Si una credencial no está con ninguno de los
  dos nombres, RustFS la recibe vacía y se niega a arrancar (y con él la API y
  el worker, que esperan a que esté sano): nunca se levanta con su clave por
  defecto. Compose no puede rechazarlo antes: con un `:?` en el valor de
  reserva (`${RUSTFS_ACCESS_KEY:-${MINIO_ROOT_USER:?…}}`), Compose 2.38, el de
  los runners de GitHub, lo evalúa aunque no se use y exigiría siempre los
  nombres de MinIO.

## Consecuencias

- (+) `docker compose up` vuelve a funcionar desde cero, con los mismos
  puertos del host (9002 para S3 y 9003 para la consola).
- (+) RustFS tiene healthcheck: la API y el worker esperan a que esté listo
  (`service_healthy`) y no solo arrancado.
- (+) El extra `[s3]` ya no instala el SDK de MinIO, que no se usaba.
- (−) RustFS no lee el formato en disco de MinIO: el volumen nuevo es
  `rustfsdata` y lo que hubiera en `miniodata` no se migra solo. Para
  conservarlo hay que copiarlo con un cliente S3 mientras el contenedor de
  MinIO siga en marcha; si no hace falta, ese volumen se borra a mano
  (README > Configuración).
- (−) RustFS es un proyecto más joven que MinIO; la versión fijada acota el
  riesgo.
- Hecho después: `s3` es el valor neutral del backend (el que fija el
  compose) y `minio` queda como alias obsoleto, que se normaliza a `s3` con un
  aviso en el log, así que un `.env` anterior sigue valiendo.
- Hecho después: el backend `s3` sirve también para AWS S3 u otro almacén
  externo, y allí los permisos deciden qué responde la API. La aplicación
  hace `HeadBucket` antes de cada subida, `PutObject`, `GetObject` y
  `DeleteObject` (limpieza de un original huérfano si la base de datos falla
  tras subir), y `CreateBucket` solo si el bucket no existe. En AWS el usuario
  del bucket necesita `s3:ListBucket` sobre el bucket y `s3:GetObject`,
  `s3:PutObject` y `s3:DeleteObject` sobre sus objetos; `s3:CreateBucket`
  solo si la aplicación debe crear el bucket. Sin `s3:ListBucket`, AWS
  responde 403 `AccessDenied` a `HeadBucket` (ninguna subida pasa) y al
  `GetObject` de un objeto que no existe, y `GET /invoices/{id}/file` da 503
  (almacén no disponible) donde debería dar 404 (original que falta): la API
  no puede distinguirlo de unas credenciales sin acceso y no añade una
  petición más por lectura para averiguarlo. El RustFS del compose usa sus
  credenciales raíz, con todos los permisos, y responde `NoSuchKey`. La
  política mínima está en el README (Configuración > Almacén S3 externo).
- Hecho después: `DS_S3_ACCESS_KEY` y `DS_S3_SECRET_KEY` ya no tienen valor
  por defecto (`minioadmin`, el de MinIO). Con `DS_STORAGE_BACKEND=s3` son
  obligatorias y la aplicación no arranca sin ellas, igual que RustFS no
  arranca con la suya vacía; el compose se las pasa desde `RUSTFS_*` (o
  `MINIO_ROOT_*`), así que un `.env` anterior sigue valiendo.
