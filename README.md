# NoteFlow

A multi-user notes app with categories, trash, CSV/JSON bulk import (via Kafka)
and an analytics dashboard (ClickHouse). React frontend, FastAPI backend,
PostgreSQL, Redis, Kafka and ClickHouse.

| Document                           | What it covers                                     |
|------------------------------------|----------------------------------------------------|
| [ARCHITECTURE.md](ARCHITECTURE.md) | How the system fits together, API, configuration   |
| [KUBERNETES.md](KUBERNETES.md)     | Kubernetes (kind) deployment, explained step by step |
| [k8s.md](k8s.md)                   | Kubernetes copy-paste deploy commands              |

## Run with Docker Compose

1. Create `.env` from `.env.example` and set strong values for
   `POSTGRES_PASSWORD`, `JWT_SECRET`, `ADMIN_PASSWORD` and `CLICKHOUSE_PASSWORD`.
   `docker-compose.yml` also needs `DATABASE_URL`, `REDIS_URL`, `KAFKA_BOOTSTRAP`
   and the `KAFKA_*` broker settings (see ARCHITECTURE.md section 13).
2. Start the stack: `docker compose up --build -d`
3. Open http://localhost:8083
4. Log in with `ADMIN_USERNAME` and `ADMIN_PASSWORD` from `.env`.
5. API docs: http://localhost:8083/docs (backend directly: http://localhost:8084)

The Compose volumes are `external: true`, so create them once if they don't exist:
`noteflow-postgres18-data`, `noteflow_noteflow-redis-data`,
`noteflow_noteflow-kafka-data`, `noteflow-clickhouse-data`
(for example `docker volume create noteflow-postgres18-data`).

## Run on Kubernetes

The app runs on a local kind cluster at https://noteflow.localhost, with the
Caddy ingress controller and Strimzi for Kafka. Start with
[KUBERNETES.md](KUBERNETES.md), or follow [k8s.md](k8s.md) for the commands only.

## Import

Upload a `.csv` with columns `title,content`, or a JSON array:
`[{"title":"Example","content":"Text"}]`
The API queues the import in Kafka and the worker inserts the notes in batches.

## Notes

- In Compose the frontend is served by nginx (`frontend/Dockerfile.dev`). On
  Kubernetes it is served by a small Node server (`frontend/Dockerfile`,
  `frontend/server.mjs`). Both proxy `/api` to the backend.
- First startup creates the tables and the admin account, then copies all notes
  into ClickHouse for analytics.
- Never commit `.env`, `k8s/secrets.yaml` or `backups/` (all are in `.gitignore`).
- Before production: replace startup schema changes with Alembic migrations, use
  strong secrets, restrict CORS, and add Kafka retry/dead-letter handling.
