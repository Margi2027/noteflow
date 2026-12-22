# NoteFlow - Docker Compose starter

This is a standalone Compose stack with separate named volumes. It does not connect to or modify your existing Kind PostgreSQL PVCs or other project volumes.

## Start
1. Copy `.env.example` to `.env`.
2. Change POSTGRES_PASSWORD, JWT_SECRET, and ADMIN_PASSWORD.
3. Run `docker compose up --build -d`.
4. Open http://localhost:8080
5. Login with ADMIN_USERNAME and ADMIN_PASSWORD from `.env`.
6. API docs: http://localhost:8080/docs

## Import
Upload a `.csv` with columns `title,content` or a JSON array:
`[{"title":"Example","content":"Text"}]`
The API queues the import in Kafka and the worker inserts notes in batches.

## Notes
- Traefik is the only HTTP entry point. The frontend is served by Node's `serve`; no Nginx is used.
- First startup creates tables and adds nullable ownership/trash/category columns to an existing notes table, then assigns unowned legacy notes to the initial admin.
- This uses a single-node Kafka broker for local development.
- Before production: replace startup schema changes with Alembic migrations; use strong secrets; restrict CORS; add TLS, backups, Kafka retry/dead-letter handling and import idempotency.
- This first UI iteration includes login, admin-created users, notes, categories, trash, analytics and CSV/JSON import. Note editing and richer category management can be added next.
