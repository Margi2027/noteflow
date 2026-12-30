NoteFlow Architecture
=====================

NoteFlow is a multi-user notes application with categories, a trash bin,
bulk CSV/JSON import and an analytics dashboard.

It is built from a small set of containerised services:

    Frontend    React single-page app (nginx in Compose, Node server in Kubernetes)
    Backend     FastAPI REST API
    Worker      Kafka consumer that runs bulk imports
    Datastores  PostgreSQL, Redis, Kafka, ClickHouse

It runs locally with Docker Compose and on Kubernetes (kind or a cloud
cluster) from the manifests in k8s/.

This document explains how the system fits together, how each request
flows through it, and why each piece exists.


Contents
--------

     1. Technology Stack
     2. System Overview
     3. Components
     4. Data Model
     5. How Requests Flow
     6. Analytics with ClickHouse
     7. Caching with Redis
     8. Bulk Import with Kafka
     9. Authentication and Authorization
    10. API Reference
    11. Deployment - Docker Compose
    12. Deployment - Kubernetes
    13. Configuration
    14. Seed Data and Maintenance Scripts
    15. Operations Cheat Sheet
    16. Known Limitations and Next Steps
    17. Repository Layout


1. Technology Stack
-------------------

| Layer              | Technology                                          | Used for                                    |
|--------------------|-----------------------------------------------------|---------------------------------------------|
| Frontend           | React 18, Vite 5, Recharts, lucide-react            | Notes, categories, trash, users, analytics  |
| Web server         | nginx-unprivileged 1.28 (Compose), Node 22 (K8s)    | Serves the SPA, proxies /api to the backend |
| Backend API        | Python 3.12, FastAPI, Uvicorn, Pydantic 2           | REST API, auth, business logic              |
| ORM / DB driver    | SQLAlchemy 2, psycopg 3                             | PostgreSQL access                           |
| Auth               | PyJWT (HS256), pwdlib (Argon2)                      | Login tokens and password hashing           |
| Primary database   | PostgreSQL 18                                       | Source of truth for all data                |
| Cache              | Redis 8.12                                          | Caching, login rate limit, import progress  |
| Message broker     | Apache Kafka (KRaft, no ZooKeeper), confluent-kafka | Asynchronous bulk-import queue              |
| Analytics database | ClickHouse 26.3, clickhouse-connect                 | Column store behind the analytics dashboard |
| Containers         | Docker multi-stage builds, Docker Compose           | Local environment                           |
| Orchestration      | Kubernetes (kind), Helm, Strimzi, Caddy ingress     | Cluster deployment                          |


2. System Overview
------------------

                            Browser (React SPA)
                                    |
             Compose: http://localhost:8083
             Kubernetes: https://noteflow.localhost (Caddy Ingress)
                                    |
                                    v
                    +-------------------------------+
                    |  frontend   (:8080)           |  serves the static SPA
                    |  /api /health /docs  ---------+-----+  reverse proxy
                    +-------------------------------+     |
                                                          v
    +------------------------------------------------------------------------+
    |  backend   (FastAPI / Uvicorn :8000)                                   |
    |  auth - users - notes - categories - trash - analytics - import        |
    +-----+---------------+-------------------+-------------------+----------+
          | SQL           | cache /           | produce           | mirror writes +
          |               | rate limit        |                   | analytics queries
          v               v                   v                   v
    +-----------+   +-----------+     +----------------+   +----------------+
    | Postgres  |   |  Redis    |     |    Kafka       |   |  ClickHouse    |
    | :5432     |   |  :6379    |     |  :9092         |   |  :8123 (HTTP)  |
    | source    |   |  derived  |     |  topic         |   |  analytics     |
    | of truth  |   |  data     |     |  noteflow.     |   |  mirror of     |
    |           |   |           |     |  imports       |   |  notes         |
    +-----^-----+   +-----^-----+     +-------+--------+   +-------^--------+
          |               |                   | consume            |
          |               |           +-------v--------+           |
          +---------------+-----------+    worker      +-----------+
           insert notes, progress     | (same image,   |  mirror imported notes
                                      |  app.worker)   |
                                      +----------------+

Design principles:

| Principle                         | What it means                                                     |
|-----------------------------------|-------------------------------------------------------------------|
| PostgreSQL is the source of truth | Redis and ClickHouse hold only derived data, rebuildable anytime  |
| Slow work is asynchronous         | Imports are queued in Kafka; the API answers 202 Accepted at once |
| Optional dependencies fail open   | Redis down = no cache; ClickHouse down = analytics from Postgres  |
| One backend image, two roles      | backend (web server) and worker (Kafka consumer) share one image  |


3. Components
-------------

3.1 Frontend (frontend/)

- A single-page React app (src/App.jsx), built by Vite into static files.
- Pages:
    Workspace : All Notes, Categories, Category Notes, Trash, Users (admin only)
    Insights  : Analytics, Chart Studio
- Every API call goes to the relative path /api/..., so the frontend never
  needs to know the backend's address. The frontend server (nginx in
  Compose, Node in Kubernetes) or the Ingress forwards those calls.
- The JWT is kept in localStorage ("token") and sent as
  "Authorization: Bearer <token>".
- Chart Studio's saved charts live only in the browser's localStorage
  (noteflow-charts-<userId>). They are not stored on the server.

Two images, one per environment:

| File           | Stage 2 (runtime)                  | Config         | Used by                     |
|----------------|------------------------------------|----------------|-----------------------------|
| Dockerfile     | node:22-alpine, node server.mjs    | server.mjs     | Kubernetes (image 1.1.0)    |
| Dockerfile.dev | nginx-unprivileged:1.28-alpine     | nginx.dev.conf | Docker Compose              |

Both build the app the same way (stage 1: node:22-alpine, npm run build)
and listen on :8080 as a non-root user (node uid 1000 / nginx uid 101).
The Kubernetes image needs no ConfigMap: server.mjs is part of the image,
and the backend address comes from BACKEND_URL (default http://backend:8000).

Routes (same in server.mjs and nginx.dev.conf):

| Path                 | Goes to                                         |
|----------------------|-------------------------------------------------|
| /                    | SPA (unknown paths fall back to index.html)     |
| /assets/             | Static files, cached for 1 year (missing = 404) |
| /api/                | backend:8000                                    |
| /health              | backend:8000                                    |
| /docs, /openapi.json | FastAPI Swagger UI and schema                   |

In Kubernetes the Caddy Ingress sends /api, /health and /docs straight to
the backend, so the frontend proxy is only used with a port-forward.


3.2 Backend API (backend/app/)

| Module             | Responsibility                                                 |
|--------------------|----------------------------------------------------------------|
| main.py            | FastAPI app, startup initialisation, every HTTP endpoint       |
| database.py        | SQLAlchemy engine/session (DATABASE_URL), get_db dependency    |
| models.py          | ORM models: User, Category, Note, ImportJob                    |
| schemas.py         | Pydantic request/response models and validation limits         |
| security.py        | Password hashing, JWT, current_user / admin_user dependencies  |
| cache.py           | Redis client, cache keys, invalidation, import progress mirror |
| kafka_io.py        | Kafka producer and shared Kafka client settings                |
| analytics_store.py | ClickHouse client, schema, sync, analytics queries, breaker    |
| worker.py          | Kafka consumer that processes import jobs                      |
| seed_*.py          | Demo and study data generators (see section 14)                |

Startup steps (initialize() in the FastAPI lifespan):

    1. Create any missing tables (Base.metadata.create_all).
    2. Additive migrations: ADD COLUMN IF NOT EXISTS user_id, category_id,
       deleted_at on notes, plus the user_id index.
    3. Create the admin account from ADMIN_USERNAME / ADMIN_PASSWORD if missing.
    4. Seed demo data if SEED_DUMMY_DATA is not "false"
       (only for accounts with no notes, so nothing is duplicated).
    5. Assign notes without an owner to the admin.
    6. Copy every note from Postgres into ClickHouse (section 6).
       If this fails, startup still continues.

With several backend replicas, a Postgres advisory lock makes sure only one
replica runs these steps at a time.

Image: multi-stage build on python:3.12-slim. The runtime stage runs as the
non-root user "app" (uid 10001) with a HEALTHCHECK on /health.


3.3 Worker

- Same image as the backend, started with: python -m app.worker
- Consumes topic noteflow.imports in consumer group noteflow-import-workers.
- Inserts notes into Postgres in batches of 100, mirrors progress into Redis,
  mirrors new notes into ClickHouse, then commits the Kafka offset (section 8).
- Touches a heartbeat file (/tmp/worker-heartbeat) on every loop. The
  Kubernetes liveness probe checks that this file is fresh.


3.4 Datastores

| Store      | What it holds                                         | If its data is lost                      |
|------------|-------------------------------------------------------|------------------------------------------|
| PostgreSQL | users, categories, notes, import_jobs                 | Real data loss - back it up              |
| Redis      | Cached analytics/categories, login counters, progress | Nothing - keys expire and are recomputed |
| Kafka      | Import job messages (noteflow.imports)                | Queued imports not yet processed         |
| ClickHouse | notes mirror (ids, owners, categories, timestamps)    | Nothing - rebuilt from Postgres on start |


4. Data Model
-------------

4.1 PostgreSQL (source of truth)

    users                        categories                   notes
    -------------------------    -------------------------    ----------------------------------
    id             PK            id          PK               id           PK
    username       unique, idx   user_id     FK -> users.id   title        varchar(120)
    password_hash  argon2        name        varchar(80)      content      text (max 5000 via API)
    role           admin | user  created_at                   user_id      FK -> users.id, idx
    is_active      bool                                       category_id  FK -> categories.id, null
    created_at                                                created_at   timestamptz
                                                              deleted_at   timestamptz, NULL = active

    import_jobs
    -------------------------------------------------
    id                          uuid string, PK
    user_id                     FK -> users.id
    status                      queued | processing | completed | failed
    total, processed, failed    counters
    created_at

Relationships:

    users 1 ----< categories 1 ----< notes
      |                               ^
      +-------------------------------+   (every note has one owner)
      |
      +----< import_jobs

Rules:

| Rule        | Detail                                                                        |
|-------------|-------------------------------------------------------------------------------|
| Soft delete | Trash sets notes.deleted_at; restore sets it to NULL; permanent = row deleted |
| Ownership   | Every query filters by user_id, except admin analytics (all users)            |
| Categories  | Per user: two users can each have "Kubernetes"; admin chart merges by name    |


4.2 ClickHouse (analytics mirror)

    CREATE TABLE notes_analytics.notes
    (
        id          UInt32,
        user_id     UInt32,
        category_id Nullable(UInt32),
        created_at  DateTime64(6, 'UTC'),
        deleted_at  Nullable(DateTime64(6, 'UTC')),  -- set = note is in the trash
        is_purged   UInt8 DEFAULT 0,                 -- 1 = permanently deleted in Postgres
        version     UInt64                           -- nanosecond timestamp; newest wins
    )
    ENGINE = ReplacingMergeTree(version)
    ORDER BY id

No titles or content are copied - only what the aggregations need.


5. How Requests Flow
--------------------

5.1 Login

    Browser --POST /api/auth/login--> backend
        |
        +-- Redis INCR login_attempts:<username>   (expires after 300 s)
        |       more than 5 attempts in the window -> 429 Too Many Requests
        +-- Postgres: load user, verify Argon2 hash, check is_active
        +-- Redis DEL login_attempts:<username>    (on success)
        +-- return JWT (valid 8 h) + {id, username, role}


5.2 Create, edit, trash, restore or delete a note

    Browser --POST/PUT/DELETE /api/notes...--> backend
        1. Validate JWT -> current user
        2. Check category ownership (if a category is given)
        3. Write to Postgres and COMMIT                   <- source of truth first
        4. Upsert the note into ClickHouse (best effort)  <- permanent delete = tombstone
        5. Delete Redis keys analytics:<user_id> and analytics:admin
        6. Return the note

If ClickHouse is unreachable in step 4, the request still succeeds. The next
full sync repairs the mirror (section 6).


5.3 Load the analytics dashboard

    GET /api/analytics
        |
        v
    Redis GET analytics:<user_id> (or analytics:admin)
        |
        +-- hit  ------------------------------------------------> return cached JSON
        |
        +-- miss --> ClickHouse synced and healthy?
                        |
                        +-- yes --> aggregate in ClickHouse, names from Postgres --+
                        |                                                          |
                        +-- no / error --> aggregate in Postgres ------------------+
                                                                                   |
                                         Redis SETEX result for 60 s  <------------+
                                                   |
                                                   v
                                return JSON  ("source": "clickhouse" or "postgres")


5.4 Bulk import

    Browser                 backend                    Kafka               worker
       |                       |                         |                    |
       | POST /api/import      |                         |                    |
       |---------------------->| 1. parse + clean rows   |                    |
       |                       | 2. ImportJob = queued   |                    |
       |                       | 3. produce message ---->|                    |
       |<-- 202 {job_id} ------|                         |                    |
       |                       |                         |---- consume ------>|
       |                       |                         |  5. status = processing
       |                       |                         |  6. insert batches of 100,
       |                       |                         |     progress -> Redis
       |                       |                         |  7. COMMIT, completed,
       |                       |                         |     mirror to ClickHouse
       |                       |                         |<-- 8. commit offset|
       | GET /api/import/{id}  |                         |                    |
       |---------------------->| owner check (Postgres)  |                    |
       |<-- progress ----------| live progress (Redis)   |                    |

Limits: title up to 120 characters, content up to 5000, at most 10,000 rows.


6. Analytics with ClickHouse
----------------------------

Why ClickHouse: the dashboard runs about nine aggregations (totals,
per-category, daily, weekly, monthly, weekday, cumulative growth, per-user)
over every note. ClickHouse is a column store built for exactly that. It keeps
analytics load off the transactional database and scales far beyond what
Postgres aggregation handles comfortably.

How the mirror stays correct (backend/app/analytics_store.py):

| Mechanism                  | What it does                                                         |
|----------------------------|----------------------------------------------------------------------|
| Write-through upserts      | Every note write inserts the note's current state with a new version |
| ReplacingMergeTree + FINAL | Several rows per note may exist; FINAL counts only the newest        |
| Tombstones                 | Permanent deletes insert a row with is_purged = 1                    |
| Full sync from Postgres    | On every backend start, after seed scripts, and on admin resync      |
| Race-safe versioning       | Sync takes its version before reading, so concurrent writes win      |
| Circuit breaker            | After a failure, skip ClickHouse for 30 s, then resync automatically |
| Postgres fallback          | Original SQL answers whenever ClickHouse is down or not yet synced   |

Analytics response:

| Field                                   | Meaning                                                |
|-----------------------------------------|--------------------------------------------------------|
| total_notes, trash_count, created_today | Headline counts (active, in trash, since UTC midnight) |
| category_distribution                   | Active notes per category name                         |
| daily_activity                          | Last 30 days                                           |
| weekly_activity                         | Last 12 weeks, bucketed to Monday                      |
| monthly_activity                        | Last 12 months (YYYY-MM)                               |
| weekday_activity                        | Last 90 days, Monday to Sunday                         |
| cumulative_activity                     | Running total per month                                |
| user_activity                           | Admin only: notes and trash count per user             |
| source                                  | "clickhouse" or "postgres"                             |

Regular users see only their own notes. Admins see every user's notes.


7. Caching with Redis
---------------------

| Key                       | Type  | TTL    | Written by           | Purpose                        |
|---------------------------|-------|--------|----------------------|--------------------------------|
| analytics:<user_id>       | JSON  | 60 s   | GET /api/analytics   | Per-user dashboard cache       |
| analytics:admin           | JSON  | 60 s   | GET /api/analytics   | Shared admin dashboard cache   |
| categories:<user_id>      | JSON  | 300 s  | GET /api/categories  | Category list cache            |
| login_attempts:<username> | count | 300 s  | POST /api/auth/login | Brute-force protection (max 5) |
| import:<job_id>           | hash  | 3600 s | worker               | Live import progress           |

Invalidation:

| Event                  | Keys deleted                         |
|------------------------|--------------------------------------|
| Any note write         | analytics:<user_id>, analytics:admin |
| Category created       | categories:<user_id>                 |
| Full ClickHouse resync | every analytics:* key                |

Failure mode: every Redis call is wrapped in try/except. A Redis outage
turns off caching and rate limiting but never breaks a request.


8. Bulk Import with Kafka
-------------------------

| Setting        | Value                                                                     |
|----------------|---------------------------------------------------------------------------|
| Topic          | noteflow.imports                                                          |
| Message key    | job_id (all messages of one job land on the same partition)               |
| Message value  | JSON {job_id, user_id, notes: [{title, content}, ...]}                    |
| Producer       | A short-lived producer per request, flush(10)                             |
| Consumer group | noteflow-import-workers                                                   |
| Offsets        | Auto-commit off; committed only after the database commit (at-least-once) |
| Idempotency    | A job already "completed" is skipped if redelivered                       |
| Authentication | None; in Kubernetes a NetworkPolicy allows only backend and worker pods   |

Kafka per environment:

| Environment    | Brokers                                | Topic settings                                       |
|----------------|----------------------------------------|------------------------------------------------------|
| Docker Compose | 1 broker, KRaft (apache/kafka 3.9.3)   | Created automatically                                |
| Kubernetes     | 1 node (controller + broker), Strimzi, | 3 partitions, replicas 1, 7-day retention, 10 MiB    |
|                | namespace noteflow-kafka               | messages (k8s/kafka/topic.yaml)                      |

If Kafka is unavailable when an import is submitted, the job is marked
"failed" and the API returns 503. Everything else keeps working.

See KUBERNETES.md Step 6 for the Kubernetes setup.


9. Authentication and Authorization
-----------------------------------

| Topic      | Detail                                                                     |
|------------|----------------------------------------------------------------------------|
| Passwords  | Hashed with Argon2 (pwdlib); plain passwords are never stored              |
| Tokens     | JWT, HS256, signed with JWT_SECRET; holds sub, username, role, exp (8 h)   |
| Every call | current_user decodes the token, loads the user, rejects bad users with 401 |
| Bootstrap  | First admin created at startup; no self-registration                       |

Roles:

| Role  | Can do                                                                                   |
|-------|------------------------------------------------------------------------------------------|
| user  | Own notes, categories, trash and imports; own analytics only                             |
| admin | Everything a user can, plus user management and analytics for all users (403 for others) |

Admin safety rules:

- An admin cannot delete their own account or remove their own admin role.
- At least one admin must always remain.


10. API Reference
-----------------

All endpoints except /livez, /health and /api/auth/login need
"Authorization: Bearer <token>". Interactive docs are served at /docs.

| Method | Path                      | Who    | Description                                     |
|--------|---------------------------|--------|-------------------------------------------------|
| GET    | /livez                    | public | Liveness: the process answers (no dependencies) |
| GET    | /health                   | public | Readiness: runs SELECT 1 on Postgres            |
| POST   | /api/auth/login           | public | Returns a JWT; rate limited per username        |
| GET    | /api/auth/me              | user   | Current user                                    |
| GET    | /api/users                | admin  | Users with active note counts                   |
| POST   | /api/users                | admin  | Create user (role = user or admin)              |
| PUT    | /api/users/{id}           | admin  | Change username, role or password               |
| DELETE | /api/users/{id}           | admin  | Delete user with all their data                 |
| GET    | /api/notes                | user   | Active notes, newest first                      |
| POST   | /api/notes                | user   | Create note                                     |
| PUT    | /api/notes/{id}           | user   | Edit note                                       |
| DELETE | /api/notes/{id}           | user   | Move note to trash                              |
| GET    | /api/trash                | user   | Trashed notes                                   |
| POST   | /api/trash/{id}/restore   | user   | Restore from trash                              |
| DELETE | /api/trash/{id}/permanent | user   | Delete permanently                              |
| GET    | /api/categories           | user   | Own categories (cached)                         |
| POST   | /api/categories           | user   | Create category (unique per user, any case)     |
| GET    | /api/analytics            | user   | Dashboard data (section 6)                      |
| POST   | /api/analytics/resync     | admin  | Rebuild the ClickHouse mirror from Postgres     |
| POST   | /api/import               | user   | Queue a CSV/JSON import (202 + job_id)          |
| GET    | /api/import/{job_id}      | owner  | Import progress                                 |

Import file format:

    CSV   title,content
    JSON  [{"title": "...", "content": "..."}]

Limit: 10,000 rows. Rows without a title are skipped.


11. Deployment - Docker Compose
-------------------------------

docker-compose.yml runs the whole stack on one machine.

| Service    | Image                              | Host port -> container | Networks                           |
|------------|------------------------------------|------------------------|------------------------------------|
| frontend   | noteflow-frontend (Dockerfile.dev) | 8083 -> 8080           | frontend, backend                  |
| backend    | noteflow-backend (built)           | 8084 -> 8000           | frontend, backend, database, kafka |
| worker     | noteflow-backend (built)           | none                   | backend, database, kafka           |
| postgres   | postgres:18-alpine                 | 5438 -> 5432           | database                           |
| redis      | redis:8.12-alpine                  | 6384 -> 6379           | database                           |
| kafka      | apache/kafka:3.9.3-rc1             | 9094 -> 9094           | kafka                              |
| clickhouse | clickhouse:26.3.77                 | 8123, 9000             | backend, database                  |

Network isolation (the frontend cannot reach any datastore directly):

    frontend-network   frontend, backend
    backend-network    frontend, backend, worker, clickhouse
    database-network   backend, worker, postgres, redis, clickhouse
    kafka-network      backend, worker, kafka

Startup order (depends_on: condition: service_healthy):

    postgres, redis, kafka, clickhouse  -->  backend, worker  -->  frontend

Persistent volumes (all external: true, so "docker compose down -v" cannot
delete them):

| Volume                       | Mounted at          |
|------------------------------|---------------------|
| noteflow-postgres18-data     | /var/lib/postgresql |
| noteflow_noteflow-redis-data | /data               |
| noteflow_noteflow-kafka-data | /var/lib/kafka/data |
| noteflow-clickhouse-data     | /var/lib/clickhouse |

Other settings: configuration from .env (section 13), restart policy
unless-stopped on every service.

URLs once running:

    App              http://localhost:8083
    API docs         http://localhost:8083/docs
    Backend direct   http://localhost:8084


12. Deployment - Kubernetes
---------------------------

All manifests are in k8s/, one folder per service, applied with plain
kubectl. Helm installs only the two operators (Strimzi and the Caddy ingress
controller). Copy-paste commands are in k8s.md, explanations in KUBERNETES.md.

12.1 Cluster layout

    +--------------------------------- Kubernetes cluster ----------------------------------+
    |                                                                                       |
    |  namespace caddy-system          namespace strimzi           namespace kube-system    |
    |  +----------------------+        +-------------------+       +-------------------+    |
    |  | Caddy ingress        |        | Strimzi operator  |       | metrics-server    |    |
    |  | controller (TLS)     |        | (manages Kafka)   |       | (optional, HPAs)  |    |
    |  +----------+-----------+        +---------+---------+       +-------------------+    |
    |             |                              | creates and runs                         |
    |             |                  ============|========= namespace noteflow-kafka ====== |
    |             |                              v                                          |
    |             |                    +--------------------------------+                   |
    |             |                    | noteflow-kafka-dual-role-0     |                   |
    |             |                    | topic noteflow.imports  :9092  |                   |
    |             |                    +---------------^----------------+                   |
    |  ===========|====================================|======= namespace noteflow ======== |
    |             |                                    |                                    |
    |      /api, /health, /docs           /            | produce / consume                  |
    |             |                       |            |                                    |
    |             v                       v            |                                    |
    |      +-------------+         +----------------+  |       +-------------+              |
    |      | backend     |<--------| frontend       |  +-------| worker (x1) |              |
    |      | HPA 2-4     |         | HPA 1-3 (Node) |          +-------------+              |
    |      +--+--+--+----+         +----------------+                                       |
    |         |  |  |        (Node proxy, used only without the Ingress)                    |
    |         v  v  v                                                                       |
    |   +----------+  +--------+  +------------+                                            |
    |   | postgres |  | redis  |  | clickhouse |                                            |
    |   | 20Gi PVC |  | 5Gi PVC|  | 20Gi PVC   |                                            |
    |   +----------+  +--------+  +------------+                                            |
    |        ^                                                                              |
    |        +-- postgres-backup CronJob (daily 12:30 IST pg_dump, 20Gi PVC, 7-day retention)|
    +---------------------------------------------------------------------------------------+

The worker also connects to postgres, redis and clickhouse (lines omitted).


12.2 Components

| Service    | Kind                           | Replicas | Requests -> limits        | Extras                            |
|------------|--------------------------------|----------|---------------------------|-----------------------------------|
| frontend   | Deployment + Service + Ingress | HPA 1-3  | 50m/64Mi -> 500m/128Mi    | PDB, Node server, TLS ingress     |
| backend    | Deployment + Service           | HPA 2-4  | 250m/384Mi -> 1 CPU/768Mi | PDB, waits for postgres           |
| worker     | Deployment (no Service)        | 1        | 200m/256Mi -> 1 CPU/768Mi | PDB, waits for backend, heartbeat |
| postgres   | StatefulSet + 2 Services       | 1        | 250m/512Mi -> 1.5Gi       | 20Gi PVC, daily backup CronJob    |
| redis      | StatefulSet + 2 Services       | 1        | 100m/256Mi -> 512Mi       | Password, AOF, LRU 384mb, 5Gi PVC |
| clickhouse | StatefulSet + 2 Services       | 1        | 500m/1Gi -> 2Gi           | 20Gi PVC                          |
| kafka      | Strimzi Kafka + KafkaNodePool  | 1        | 250m/1Gi -> 1Gi           | Own namespace, no auth, RF 1      |

Stateful services have no CPU limit (avoids throttling a database). Every
container has a memory limit. All data volumes keep their data if the
StatefulSet is deleted (PVC retention policy Retain).


12.3 Startup order

    namespaces, configmap, secrets
              |
              v
    postgres ----> redis ----> clickhouse         (data stores)
              |
              v
    Strimzi operator --> kafka/ (Kafka, node pool, topic in noteflow-kafka)
              |
              v
    backend   (init container waits for postgres:5432)
              |
              v
    worker    (init container waits for backend /health)
              |
              v
    frontend --> Caddy ingress controller + Ingress --> NetworkPolicies

The backend starts without Kafka (only imports fail until it is up), so the
Kafka step can also come later. The backend and worker reach Kafka at
noteflow-kafka-kafka-bootstrap.noteflow-kafka.svc:9092.


12.4 Health probes

| Service    | Startup              | Readiness          | Liveness                 |
|------------|----------------------|--------------------|--------------------------|
| backend    | /livez (up to 5 min) | /health (Postgres) | /livez (no dependencies) |
| frontend   | -                    | HTTP on :8080      | HTTP on :8080            |
| worker     | -                    | -                  | heartbeat file is fresh  |
| postgres   | pg_isready           | pg_isready         | pg_isready               |
| redis      | redis-cli ping       | redis-cli ping     | redis-cli ping           |
| clickhouse | /ping                | /ping              | /ping                    |

Liveness never depends on another service, so a database outage does not
restart-loop every backend pod.


12.5 Security

| Control              | How                                                                    |
|----------------------|------------------------------------------------------------------------|
| Pod Security         | Namespace enforces "restricted": non-root, no privilege escalation     |
| Container hardening  | Read-only root filesystem, all capabilities dropped, seccomp           |
| Service accounts     | One per service, no API token mounted                                  |
| Secrets              | noteflow-secrets (5 keys); k8s/secrets.yaml is git-ignored             |
| Kafka                | No login; Strimzi NetworkPolicy allows only backend and worker pods    |
| TLS                  | Terminated at Caddy; certificate automatic (local CA or Let's Encrypt) |
| Resource guard rails | LimitRange defaults + ResourceQuota (8 CPU, 16Gi, 200Gi storage)       |

Network policies (default: deny all inbound traffic, then allow only these):

| To         | Allowed from                          | Port |
|------------|---------------------------------------|------|
| frontend   | caddy-system namespace                | 8080 |
| backend    | Caddy ingress, frontend, worker       | 8000 |
| postgres   | backend, worker, postgres-backup      | 5432 |
| redis      | backend, worker                       | 6379 |
| clickhouse | backend, worker                       | 8123 |
| kafka      | backend, worker (policy from Strimzi) | 9092 |


12.6 Releases and rollback

    1. Build a new image tag, for example 1.0.1, and kind load it.
    2. Change image: in backend/ and worker/ (or frontend/) deployment.yaml.
    3. kubectl apply -f k8s/backend/ -f k8s/worker/

Pods are replaced one at a time (maxUnavailable 0), so there is no downtime.

    Roll back:  kubectl -n noteflow rollout undo deploy/backend


13. Configuration
-----------------

Compose reads .env. Kubernetes reads the ConfigMap noteflow-config and the
Secret noteflow-secrets.

| Variable                          | Used by                     | Purpose                                    |
|-----------------------------------|-----------------------------|--------------------------------------------|
| DATABASE_URL                      | backend, worker             | SQLAlchemy URL to Postgres                 |
| POSTGRES_USER / _PASSWORD / _DB   | postgres                    | Database bootstrap                         |
| REDIS_URL                         | backend, worker             | e.g. redis://:<pw>@redis:6379/0            |
| KAFKA_BOOTSTRAP                   | backend, worker             | kafka:9092 (Compose) /                     |
|                                   |                             | noteflow-kafka-kafka-bootstrap.            |
|                                   |                             | noteflow-kafka.svc:9092 (Kubernetes)       |
| KAFKA_SECURITY_PROTOCOL, _SASL_*  | backend, worker             | Optional; unset = no Kafka login (default) |
| CLICKHOUSE_HOST / _PORT           | backend, worker             | clickhouse:8123                            |
| CLICKHOUSE_DB / _USER / _PASSWORD | clickhouse, backend, worker | Created by ClickHouse on first start       |
| JWT_SECRET                        | backend                     | Token signing key (32+ random characters)  |
| ADMIN_USERNAME / ADMIN_PASSWORD   | backend                     | Initial admin account                      |
| SEED_DUMMY_DATA                   | backend                     | "false" turns off demo seeding (K8s: true) |
| WORKER_HEARTBEAT_FILE             | worker                      | Liveness file (/tmp/worker-heartbeat)      |

In Kubernetes, DATABASE_URL and REDIS_URL are assembled inside the
Deployments from the ConfigMap values and the Secret passwords.

Templates: .env.example and k8s/secrets.yaml.example. Never commit a real
.env or k8s/secrets.yaml.


14. Seed Data and Maintenance Scripts
-------------------------------------

All scripts run inside the backend container, write only to Postgres, then
resync ClickHouse and clear the analytics cache.

| Command                                           | What it does                               |
|---------------------------------------------------|--------------------------------------------|
| automatic on startup (seed_data.py)               | Demo users and notes for a new install     |
| python -m app.seed_bulk_notes [--count N]         | Topic-based study notes over the past year |
| python -m app.seed_concept_notes --target-total N | Concept notes until N active notes exist   |
| python -m app.backfill_demo_dates                 | Spreads demo note dates over ~75 days      |

Add --remove to the seed scripts to delete what they created.

Study content: 1,039 curated entries (111 subtopics in seed_content/, 928
concepts in seed_concepts/) covering Kubernetes, Docker, Linux, Git & CI/CD,
Terraform, AWS, Networking, Databases and Monitoring. Notes get realistic
dates (weekday-heavy, growing toward today), so every chart has data.

Run a script:

    Compose     docker exec noteflow-backend python -m app.seed_concept_notes --target-total 10000
    Kubernetes  kubectl -n noteflow exec deploy/backend -- python -m app.seed_concept_notes --target-total 10000


15. Operations Cheat Sheet
--------------------------

15.1 Docker Compose

Start or rebuild:

    docker compose up -d --build
    docker compose up -d --build backend worker

Logs and health:

    docker compose logs -f backend worker
    docker logs noteflow-backend 2>&1 | grep '\[clickhouse\]'
    curl -s localhost:8084/health
    docker compose ps

Rebuild the ClickHouse mirror (admin token):

    curl -X POST localhost:8084/api/analytics/resync -H "Authorization: Bearer $TOKEN"

Inspect data:

    docker exec -it noteflow-postgres psql -U noteflow -d noteflow
    docker exec -it noteflow-redis redis-cli --scan --pattern 'analytics:*'
    docker exec -it noteflow-clickhouse clickhouse-client --user analytics_user --password "$CLICKHOUSE_PASSWORD" -d notes_analytics -q "SELECT countIf(is_purged = 0) FROM notes FINAL"
    docker exec noteflow-kafka /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server localhost:9092 --describe --group noteflow-import-workers

Back up and restore Postgres (the only store that must be backed up):

    docker exec noteflow-postgres pg_dump -U noteflow -d noteflow | gzip > backups/noteflow-$(date +%F).sql.gz
    gunzip -c backups/noteflow-YYYY-MM-DD.sql.gz | docker exec -i noteflow-postgres psql -U noteflow -d noteflow


15.2 Kubernetes

Status and logs:

    kubectl -n noteflow get pods,svc,pvc,ingress,hpa,pdb
    kubectl -n noteflow-kafka get pods,kafka,kafkatopic
    kubectl -n noteflow logs -f deploy/backend
    kubectl -n noteflow logs -f deploy/worker

Inspect data:

    kubectl -n noteflow exec -it postgres-0 -- psql -U noteflow -d noteflow
    kubectl -n noteflow exec redis-0 -- sh -c 'redis-cli -a "$REDIS_PASSWORD" --no-auth-warning --scan --pattern "analytics:*"'
    kubectl -n noteflow exec clickhouse-0 -- sh -c 'clickhouse-client --user "$CLICKHOUSE_USER" --password "$CLICKHOUSE_PASSWORD" -d notes_analytics -q "SELECT countIf(is_purged = 0) FROM notes FINAL"'
    kubectl -n noteflow-kafka exec noteflow-kafka-dual-role-0 -- bin/kafka-consumer-groups.sh --bootstrap-server localhost:9092 --describe --group noteflow-import-workers

Back up Postgres now:

    kubectl -n noteflow create job --from=cronjob/postgres-backup backup-now

Restart or roll back:

    kubectl -n noteflow rollout restart deploy/backend
    kubectl -n noteflow rollout undo deploy/backend


16. Known Limitations and Next Steps
------------------------------------

| Area               | Current state                                 | Recommended next step                       |
|--------------------|-----------------------------------------------|---------------------------------------------|
| Schema migrations  | create_all + ad-hoc ALTER TABLE at startup    | Alembic migrations as a deploy step         |
| Note listing       | GET /api/notes returns every note             | Server-side pagination and search           |
| CORS               | allow_origins = ["*"]                         | Restrict to the real frontend origin        |
| Token storage      | JWT in localStorage, no refresh or revocation | httpOnly cookies or short tokens + refresh  |
| Compose ports      | Datastores published on all host interfaces   | Bind to 127.0.0.1 or remove host ports      |
| Kafka retries      | No retry with backoff, no dead-letter topic   | Retries with backoff and a DLQ topic        |
| Kafka producer     | New producer per request                      | One long-lived producer                     |
| Datastore HA       | One replica of Postgres, Redis and ClickHouse | CloudNativePG / managed services            |
| Backups            | Daily dumps stay inside the cluster           | Copy dumps to object storage                |
| Secrets            | .env file / plain Kubernetes Secret           | Vault, cloud KMS or External Secrets        |
| Compose TLS        | None (Kubernetes has TLS at the ingress)      | Reverse proxy with TLS if exposed           |
| Kafka (Kubernetes) | 1 node, replication 1, no TLS or login        | 3 nodes, replication 3, TLS + SCRAM auth    |
| .env.example       | Missing DATABASE_URL, REDIS_URL, Kafka keys   | Add every key docker-compose.yml needs      |
| Fresh-install seed | seed_data.py still uses a generic template    | Use the curated seed_concepts content       |


17. Repository Layout
---------------------

    noteflow-new/
    |-- ARCHITECTURE.md             this document
    |-- README.md                   quick start (Docker Compose)
    |-- KUBERNETES.md               Kubernetes guide with explanations
    |-- k8s.md                      Kubernetes copy-paste deploy commands
    |-- kind-cluster.yaml           kind cluster "k8" with ports 80/443
    |-- docker-compose.yml          local stack
    |-- .env.example                configuration template
    |-- backups/                    Postgres dumps (real data - keep private, git-ignored)
    |
    |-- backend/
    |   |-- Dockerfile              multi-stage Python image, non-root
    |   |-- requirements.txt
    |   +-- app/
    |       |-- main.py             API + startup
    |       |-- models.py           ORM models
    |       |-- schemas.py          Pydantic schemas
    |       |-- database.py         SQLAlchemy engine/session
    |       |-- security.py         JWT + Argon2 + role checks
    |       |-- cache.py            Redis helpers
    |       |-- kafka_io.py         Kafka producer
    |       |-- worker.py           Kafka consumer (import worker)
    |       |-- analytics_store.py  ClickHouse mirror + analytics queries
    |       |-- seed_*.py           demo and study data generators
    |       |-- seed_content/       topic content
    |       +-- seed_concepts/      concept content, one file per category
    |
    |-- frontend/
    |   |-- Dockerfile              Node build -> node server.mjs (Kubernetes image)
    |   |-- Dockerfile.dev          Node build -> nginx (Compose)
    |   |-- server.mjs              static files + /api proxy (Kubernetes)
    |   |-- nginx.dev.conf          static files + /api proxy (Compose)
    |   |-- vite.config.js          dev server proxy
    |   +-- src/App.jsx             the React application
    |
    +-- k8s/
        |-- namespace.yaml          namespaces noteflow + noteflow-kafka, LimitRange, ResourceQuota
        |-- configmap.yaml          non-secret settings
        |-- secrets.yaml.example    secret template (real secrets.yaml is local only)
        |-- network-policies.yaml   default deny + allow rules
        |-- frontend/               Deployment, HPA, PDB, Service, Ingress
        |-- backend/                Deployment, HPA, PDB, Service
        |-- worker/                 Deployment, PDB
        |-- postgres/               StatefulSet, Services, backup CronJob
        |-- redis/                  StatefulSet, config, Services
        |-- clickhouse/             StatefulSet, config, Services
        |-- kafka/                  Strimzi Kafka (cluster.yaml), node pool, topic
        +-- caddy/values.yaml       Helm values for the Caddy ingress controller
