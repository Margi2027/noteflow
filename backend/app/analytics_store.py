"""ClickHouse-backed analytics store.

Postgres stays the source of truth for notes. ClickHouse holds a mirror of
the columns the analytics dashboard aggregates over (no titles or content),
and /api/analytics runs its aggregations here instead of on Postgres.

How the mirror stays correct:

* Every note write (create, edit, trash, restore, permanent delete, bulk
  import, user deletion) upserts the affected rows here after the Postgres
  commit succeeds.
* The table is a ReplacingMergeTree keyed by note id with a nanosecond
  `version`, so an upsert is just an insert: reading with FINAL returns the
  newest row per note. A permanent delete inserts a tombstone
  (is_purged = 1) instead of deleting anything.
* On backend startup (and from the admin resync endpoint), the whole notes
  table is copied from Postgres. That backfills every note that existed
  before ClickHouse was wired in, and repairs any drift left by a write that
  reached Postgres but not ClickHouse. Nothing in Postgres is ever modified
  or removed by this module.

Writes here are best-effort: a ClickHouse outage never fails a user's
request, and the analytics endpoint falls back to Postgres until the mirror
has been synced again.
"""

import os
import threading
import time
from datetime import datetime, timezone

import clickhouse_connect
from sqlalchemy import select

from .models import Note

CLICKHOUSE_HOST = os.getenv("CLICKHOUSE_HOST", "clickhouse")
CLICKHOUSE_PORT = int(os.getenv("CLICKHOUSE_PORT", "8123"))
CLICKHOUSE_USER = os.getenv("CLICKHOUSE_USER", "default")
CLICKHOUSE_PASSWORD = os.getenv("CLICKHOUSE_PASSWORD", "")
CLICKHOUSE_DB = os.getenv("CLICKHOUSE_DB", "default")

TABLE = "notes"
COLUMNS = ["id", "user_id", "category_id", "created_at", "deleted_at", "is_purged", "version"]
SYNC_BATCH_SIZE = 10_000
RESYNC_RETRY_SECONDS = 30

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

_client = None
_client_lock = threading.Lock()
_sync_lock = threading.Lock()
_ready = False  # True once a full sync from Postgres has succeeded
_last_sync_attempt = 0.0
_down_until = 0.0  # circuit breaker: skip ClickHouse until this monotonic time


def get_client():
    """One shared HTTP client. Without a session id it is safe to use from
    FastAPI's worker threads concurrently."""
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                _client = clickhouse_connect.get_client(
                    host=CLICKHOUSE_HOST,
                    port=CLICKHOUSE_PORT,
                    username=CLICKHOUSE_USER,
                    password=CLICKHOUSE_PASSWORD,
                    database=CLICKHOUSE_DB,
                    connect_timeout=3,
                    send_receive_timeout=15,
                    autogenerate_session_id=False,
                )
    return _client


def ensure_schema() -> None:
    get_client().command(f"""
        CREATE TABLE IF NOT EXISTS {TABLE}
        (
            id          UInt32,
            user_id     UInt32,
            category_id Nullable(UInt32),
            created_at  DateTime64(6, 'UTC'),
            deleted_at  Nullable(DateTime64(6, 'UTC')),  -- set = note is in the trash
            is_purged   UInt8 DEFAULT 0,                 -- 1 = permanently deleted in Postgres
            version     UInt64                           -- newest version wins under FINAL
        )
        ENGINE = ReplacingMergeTree(version)
        ORDER BY id
    """)


def is_ready() -> bool:
    return _ready


def mark_down(exc: Exception) -> None:
    """Called after any failed ClickHouse call. For RESYNC_RETRY_SECONDS no
    request waits on ClickHouse again, and since writes may now be missing
    from the mirror, analytics use Postgres until a full resync succeeds
    (attempted automatically once the window has passed)."""
    global _ready, _down_until, _last_sync_attempt
    now = time.monotonic()
    _ready = False
    _down_until = now + RESYNC_RETRY_SECONDS
    _last_sync_attempt = now
    print(f"[clickhouse] unavailable, using Postgres for analytics and retrying in {RESYNC_RETRY_SECONDS}s: {exc}")


def is_down() -> bool:
    return time.monotonic() < _down_until


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _row(note_id, user_id, category_id, created_at, deleted_at, version):
    return [note_id, user_id or 0, category_id, _utc(created_at) or _EPOCH, _utc(deleted_at), 0, version]


def rows_for(notes) -> list[list]:
    """Snapshot notes as ClickHouse rows. Call this while the ORM objects are
    still loaded (e.g. before a commit expires them) if that matters."""
    version = time.time_ns()
    return [
        _row(n.id, n.user_id, n.category_id, n.created_at, n.deleted_at, version)
        for n in notes
    ]


def insert_rows(rows: list[list]) -> None:
    """Best-effort insert: logs and moves on if ClickHouse is unavailable."""
    if not rows:
        return
    if is_down():
        return  # the resync that follows recovery will include these rows
    try:
        get_client().insert(TABLE, rows, column_names=COLUMNS)
    except Exception as exc:
        mark_down(exc)


def upsert_notes(notes) -> None:
    insert_rows(rows_for(notes))


def purge_notes(note_ids) -> None:
    """Record that notes were permanently deleted from Postgres."""
    version = time.time_ns()
    insert_rows([[note_id, 0, None, _EPOCH, None, 1, version] for note_id in note_ids])


def sync_from_postgres(db) -> dict:
    """Copy every note from Postgres into ClickHouse and tombstone ids that no
    longer exist there. Read-only on Postgres; safe to run any time.

    The version is taken *before* reading Postgres, so a write that lands
    while the sync is running carries a higher version and wins.
    """
    global _ready, _last_sync_attempt, _down_until

    with _sync_lock:
        _last_sync_attempt = time.monotonic()
        ensure_schema()
        client = get_client()
        version = time.time_ns()

        result = db.execute(
            select(Note.id, Note.user_id, Note.category_id, Note.created_at, Note.deleted_at)
            .execution_options(yield_per=SYNC_BATCH_SIZE)
        )

        pg_ids = set()
        for partition in result.partitions():
            rows = [_row(*r, version) for r in partition]
            pg_ids.update(r[0] for r in rows)
            client.insert(TABLE, rows, column_names=COLUMNS)

        live_ids = {
            r[0]
            for r in client.query(f"SELECT id FROM {TABLE} FINAL WHERE is_purged = 0").result_rows
        }
        stale = sorted(live_ids - pg_ids)
        for start in range(0, len(stale), SYNC_BATCH_SIZE):
            client.insert(
                TABLE,
                [[i, 0, None, _EPOCH, None, 1, version] for i in stale[start:start + SYNC_BATCH_SIZE]],
                column_names=COLUMNS,
            )

        _ready = True
        _down_until = 0.0
        summary = {"synced": len(pg_ids), "purged": len(stale)}
        print(f"[clickhouse] synced notes from Postgres: {summary}")
        return summary


def try_sync(session_factory, *, force: bool = False) -> bool:
    """Run a full sync unless one already succeeded; never raises. Retries
    are throttled so a down ClickHouse isn't hammered on every request."""
    if _ready and not force:
        return True
    if not force and time.monotonic() - _last_sync_attempt < RESYNC_RETRY_SECONDS:
        return False
    db = session_factory()
    try:
        sync_from_postgres(db)
        return True
    except Exception as exc:
        mark_down(exc)
        return False
    finally:
        db.close()


# --------------------------------------------------
# ANALYTICS QUERIES
# --------------------------------------------------

def _micros(value: datetime) -> int:
    return int(_utc(value).timestamp() * 1_000_000)


def query_analytics(user_id: int | None, *, today_start: datetime, since_30d: datetime,
                    since_12w: datetime, since_90d: datetime, since_365d: datetime) -> dict:
    """Raw aggregates over active (non-purged) notes. user_id=None means all
    users (admin view). Names for categories/users are resolved by the
    caller from Postgres, which owns those tables."""
    client = get_client()
    params = {
        "uid": user_id or 0,
        "today": _micros(today_start),
        "d30": _micros(since_30d),
        "w12": _micros(since_12w),
        "d90": _micros(since_90d),
        "d365": _micros(since_365d),
    }
    owner = "1" if user_id is None else "user_id = {uid:UInt32}"
    base = f"FROM {TABLE} FINAL WHERE is_purged = 0 AND {owner}"
    active = f"{base} AND deleted_at IS NULL"

    def ts(name):
        return f"fromUnixTimestamp64Micro({{{name}:Int64}}, 'UTC')"

    def rows(sql):
        return client.query(sql, parameters=params).result_rows

    totals = rows(f"""
        SELECT
            countIf(deleted_at IS NULL),
            countIf(deleted_at IS NOT NULL),
            countIf(deleted_at IS NULL AND created_at >= {ts('today')}),
            countIf(deleted_at IS NULL AND created_at <  {ts('d365')})
        {base}
    """)[0]

    return {
        "total_notes": totals[0],
        "trash_count": totals[1],
        "created_today": totals[2],
        "growth_baseline": totals[3],
        # (user_id, category_id, count)
        "categories": rows(f"""
            SELECT user_id, category_id, count() {active} AND category_id IS NOT NULL
            GROUP BY user_id, category_id
        """),
        "daily": rows(f"""
            SELECT toDate(created_at) AS day, count() {active} AND created_at >= {ts('d30')}
            GROUP BY day ORDER BY day
        """),
        "weekly": rows(f"""
            SELECT toMonday(created_at) AS week, count() {active} AND created_at >= {ts('w12')}
            GROUP BY week ORDER BY week
        """),
        "monthly": rows(f"""
            SELECT formatDateTime(created_at, '%Y-%m') AS month, count() {active} AND created_at >= {ts('d365')}
            GROUP BY month ORDER BY month
        """),
        # ClickHouse: 1 = Monday ... 7 = Sunday
        "weekday": rows(f"""
            SELECT toDayOfWeek(created_at) AS dow, count() {active} AND created_at >= {ts('d90')}
            GROUP BY dow
        """),
        # (user_id, active, trashed) - only meaningful for the admin view
        "per_user": rows(f"""
            SELECT user_id, countIf(deleted_at IS NULL), countIf(deleted_at IS NOT NULL) {base}
            GROUP BY user_id
        """) if user_id is None else [],
    }
