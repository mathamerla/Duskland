# Local containers

Requirements: Docker Engine and Docker Compose v2+ with `service_completed_successfully` support.
This stack is for disposable local data and later DAST work. It does not publish an image or deploy infrastructure.

## Start

Choose a unique Compose project name to isolate containers, the network and the database volume.
Use only test credentials. For this MVP, choose a password containing only letters and digits
(to avoid connection-string and Compose interpolation delimiters).

```bash
export COMPOSE_PROJECT_NAME=duskland-sec071-local
export DUSKLAND_IMAGE_TAG=sec071-local
export DUSKLAND_API_PORT=8080
read -r -s -p 'Disposable DB password: ' DUSKLAND_DB_PASSWORD
export DUSKLAND_DB_PASSWORD
# Do not print `docker compose config`: it expands runtime credentials.
docker compose config --quiet
docker compose build
docker compose up -d
curl --fail http://127.0.0.1:8080/health
```

API and migration services use the same image. PostgreSQL has no published host port;
the API binds to localhost. The database network is internal; API also joins a frontend network
to support the published localhost port. Credentials enter the
containers at runtime; Docker administrators can inspect container environment variables.
No production credentials belong in this stack. The image contains only published application
files and the ASP.NET runtime, and runs as the image's non-root application user.

The startup sequence is healthy PostgreSQL -> migration process exits 0 -> API starts.
The migration service runs `dotnet Duskland.Api.dll --migrate`. The ordinary API process
never migrates. Migration mode never starts HTTP. Products runs before Inventory, with
separate EF histories in `product` and `inventory`. A repeated migration is a no-op when current.
No rollback across modules is provided: if Inventory fails, completed Products migrations remain.
Fix the cause and rerun. Do not start simultaneous migrators against the same database.

`/health` checks a database connection and `SELECT 1` with a three-second cancellation deadline.
It returns 200 or 503 without database details. It is not a schema check or a separate liveness probe.
Test a real database endpoint as well:

```bash
curl --fail -H 'Content-Type: application/json' \
  -d '{"sku":"smoke-1","name":"Smoke product","price":10}' \
  -D - http://127.0.0.1:8080/api/stores/7b2a9d8c-4f1e-45b6-bd4e-e17f3a8b2c5d/products/
curl --fail http://127.0.0.1:8080/api/stores/7b2a9d8c-4f1e-45b6-bd4e-e17f3a8b2c5d/products/
```

## Update and resume

A restart of API does not apply schema changes. Stop API before explicitly running the
migration process for a new build, and start it only if migration succeeds:

```bash
docker compose stop api
docker compose build
docker compose up -d postgres
docker compose run --rm migrate && docker compose up -d --force-recreate api
```

Inspect `docker compose ps -a` and `docker compose logs migrate` for module progress and exit status.
Migration failure logs intentionally omit provider exception messages, SQL and connection details.
Do not publish raw diagnostic logs. The database volume persists across ordinary `down`/`up`.
Changing `POSTGRES_PASSWORD` does not change credentials already initialized in a persistent volume.

## Verification and cleanup

```bash
dotnet test Duskland.slnx -m:1
# With the stack running, stopping PostgreSQL should make /health return 503:
docker compose stop postgres
curl -i http://127.0.0.1:8080/health
docker compose start postgres
# Preserve data:
docker compose down
# Only for this disposable test project's data, after confirming project identity:
docker compose down --volumes --remove-orphans
```

Process integration tests cover a fresh database, preservation on repeat, failure of Inventory
with completed Products, recovery, absence of HTTP in migration mode, absence of migrations
in ordinary mode, and health responses during database failure. Containers are owned by
Testcontainers. Never remove unrelated resources or run global prune.

Base images use explicit .NET SDK/runtime versions and PostgreSQL 16. The Dockerfile pins
.NET image digests; Compose pins the PostgreSQL digest. Updating them requires rebuilding and
repeating verification. Separate DDL/DML database identities and production deployment controls
remain future work. Trivy, registry publication and DAST are outside SEC-07.1.
