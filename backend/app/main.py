
import csv
import io
import json
import os
import uuid

from contextlib import asynccontextmanager
from datetime import datetime, timezone, timedelta

from fastapi import FastAPI, Depends, HTTPException, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware

from sqlalchemy import select, func, literal_column, extract
from sqlalchemy.orm import Session

import redis

from .database import Base, engine, get_db, SessionLocal
from .models import User, Note, NoteDraft, Category, ImportJob
from .schemas import (
    LoginIn, UserCreate, UserUpdate, UserOut, NoteIn, NoteOut, CategoryIn, DraftIn, DraftOut,
)
from .security import (
    hash_password,
    verify_password,
    create_token,
    current_user,
    admin_user,
)
from .kafka_io import publish_import
from . import analytics_store
from .builtin_notes import ensure_builtin_notes
from .seed_data import seed_dummy_data, seed_dummy_users, seed_dummy_user_notes
from .cache import (
    cache,
    analytics_cache_key,
    invalidate_analytics_cache,
    invalidate_all_analytics_cache,
    categories_cache_key,
    get_cached_import_job,
)


# --------------------------------------------------
# REDIS-BACKED FEATURE SETTINGS
# --------------------------------------------------

LOGIN_MAX_ATTEMPTS = 5
LOGIN_WINDOW_SECONDS = 300  # 5 minutes
ANALYTICS_CACHE_TTL = 60  # seconds
CATEGORIES_CACHE_TTL = 300  # seconds
DRAFT_MAX_AGE_DAYS = 30  # abandoned editor drafts are removed at startup


# --------------------------------------------------
# DATABASE INITIALIZATION
# --------------------------------------------------

STARTUP_LOCK_ID = 727274  # arbitrary, app-wide Postgres advisory lock id


def initialize():
    """Run startup tasks. With several backend replicas starting at once,
    a Postgres advisory lock makes them run one after another instead of
    racing on table creation, the admin account and seeding."""

    if engine.dialect.name != "postgresql":
        _initialize()
        return

    with engine.connect() as lock_conn:
        lock_conn.exec_driver_sql(f"SELECT pg_advisory_lock({STARTUP_LOCK_ID})")
        try:
            _initialize()
        finally:
            lock_conn.exec_driver_sql(f"SELECT pg_advisory_unlock({STARTUP_LOCK_ID})")


def _initialize():

    Base.metadata.create_all(bind=engine)

    # Additive compatibility migration
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "ALTER TABLE notes ADD COLUMN IF NOT EXISTS user_id INTEGER"
        )

        conn.exec_driver_sql(
            "ALTER TABLE notes ADD COLUMN IF NOT EXISTS category_id INTEGER"
        )

        conn.exec_driver_sql(
            "ALTER TABLE notes ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ"
        )

        conn.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_notes_user_id ON notes(user_id)"
        )

    db = next(get_db())

    try:
        admin_name = os.getenv("ADMIN_USERNAME", "admin")
        admin_pass = os.getenv(
            "ADMIN_PASSWORD",
            "ChangeThisAdminPassword123!"
        )

        admin = db.scalar(
            select(User).where(User.username == admin_name)
        )

        if not admin:
            admin = User(
                username=admin_name,
                password_hash=hash_password(admin_pass),
                role="admin",
            )

            db.add(admin)
            db.commit()
            db.refresh(admin)

        if os.getenv("SEED_DUMMY_DATA", "true").lower() != "false":
            seed_dummy_data(db, admin)
            seed_dummy_users(db)
            seed_dummy_user_notes(db)

        # Notes that ship with the app: ensured on every deploy, independent
        # of SEED_DUMMY_DATA. Only missing ones are created; never overwritten.
        created = ensure_builtin_notes(db, admin)
        if created:
            print(f"[builtin-notes] created {len(created)} note(s)")

        # Drop editor drafts nobody came back to (tab closed, never reopened).
        db.query(NoteDraft).filter(
            NoteDraft.updated_at < datetime.now(timezone.utc) - timedelta(days=DRAFT_MAX_AGE_DAYS)
        ).delete(synchronize_session=False)

        # Assign existing unowned notes to admin
        db.query(Note).filter(
            Note.user_id.is_(None)
        ).update(
            {Note.user_id: admin.id}
        )

        db.commit()

    finally:
        db.close()

    # Copy every existing note into ClickHouse (backfill + drift repair).
    # Never blocks startup: on failure, analytics keep using Postgres and
    # the sync is retried on later analytics requests.
    if analytics_store.try_sync(SessionLocal, force=True):
        invalidate_all_analytics_cache()


# --------------------------------------------------
# APPLICATION LIFESPAN
# --------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):

    initialize()

    yield

    cache.close()


# --------------------------------------------------
# FASTAPI APPLICATION
# --------------------------------------------------

app = FastAPI(
    title="NoteFlow API",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# --------------------------------------------------
# HEALTH CHECK
# --------------------------------------------------

@app.get("/livez")
def livez():
    """Liveness: the process is up and serving. Deliberately touches no
    dependency, so a database blip does not make Kubernetes restart pods."""

    return {"status": "ok"}


@app.get("/health")
def health(db: Session = Depends(get_db)):

    db.execute(select(1))

    return {"status": "ok"}


# --------------------------------------------------
# AUTHENTICATION
# --------------------------------------------------

@app.post("/api/auth/login")
def login(data: LoginIn, db: Session = Depends(get_db)):

    attempts_key = f"login_attempts:{data.username.strip().lower()}"

    try:
        attempts = cache.incr(attempts_key)
        if attempts == 1:
            cache.expire(attempts_key, LOGIN_WINDOW_SECONDS)
        if attempts > LOGIN_MAX_ATTEMPTS:
            raise HTTPException(
                status_code=429,
                detail="Too many login attempts. Please try again in a few minutes.",
            )
    except redis.RedisError:
        pass  # fail open: a down cache shouldn't lock everyone out of logging in

    user = db.scalar(
        select(User).where(User.username == data.username)
    )

    if (
        not user
        or not user.is_active
        or not verify_password(data.password, user.password_hash)
    ):
        raise HTTPException(
            status_code=401,
            detail="Incorrect username or password",
        )

    try:
        cache.delete(attempts_key)
    except redis.RedisError:
        pass

    return {
        "access_token": create_token(user),
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "username": user.username,
            "role": user.role,
        },
    }


@app.get("/api/auth/me")
def me(user: User = Depends(current_user)):

    return {
        "id": user.id,
        "username": user.username,
        "role": user.role,
    }


# --------------------------------------------------
# USER MANAGEMENT (ADMIN ONLY)
# --------------------------------------------------

@app.post("/api/users", response_model=UserOut, status_code=201)
def create_user(
    data: UserCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):

    if data.role not in ("user", "admin"):
        raise HTTPException(
            status_code=400,
            detail="Role must be user or admin",
        )

    if db.scalar(
        select(User).where(User.username == data.username)
    ):
        raise HTTPException(
            status_code=409,
            detail="Username already exists",
        )

    user = User(
        username=data.username,
        password_hash=hash_password(data.password),
        role=data.role,
    )

    db.add(user)
    db.commit()
    db.refresh(user)

    return user


@app.get("/api/users")
def list_users(
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):

    rows = db.execute(
        select(
            User.id,
            User.username,
            User.role,
            func.count(Note.id),
        )
        .outerjoin(
            Note,
            (Note.user_id == User.id)
            & Note.deleted_at.is_(None),
        )
        .group_by(User.id)
        .order_by(User.username)
    ).all()

    return [
        {
            "id": row[0],
            "username": row[1],
            "role": row[2],
            "notes_count": row[3],
        }
        for row in rows
    ]


@app.put("/api/users/{user_id}", response_model=UserOut)
def update_user(
    user_id: int,
    data: UserUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):

    user = db.get(User, user_id)

    if not user:
        raise HTTPException(404, "User not found")

    if data.role is not None and data.role not in ("user", "admin"):
        raise HTTPException(400, "Role must be user or admin")

    if data.username is not None:
        new_username = data.username.strip()

        if db.scalar(
            select(User).where(
                User.username == new_username,
                User.id != user.id,
            )
        ):
            raise HTTPException(409, "Username already exists")

        user.username = new_username

    if data.role is not None and data.role != user.role:

        if user.id == admin.id and data.role != "admin":
            raise HTTPException(400, "You cannot remove your own admin role")

        if user.role == "admin":
            remaining_admins = db.scalar(
                select(func.count(User.id)).where(
                    User.role == "admin",
                    User.id != user.id,
                )
            )

            if not remaining_admins:
                raise HTTPException(400, "At least one admin must remain")

        user.role = data.role

    if data.password:
        user.password_hash = hash_password(data.password)

    db.commit()
    db.refresh(user)

    return user


@app.delete("/api/users/{user_id}", status_code=204)
def delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):

    if user_id == admin.id:
        raise HTTPException(400, "You cannot delete your own account")

    user = db.get(User, user_id)

    if not user:
        raise HTTPException(404, "User not found")

    if user.role == "admin":
        remaining_admins = db.scalar(
            select(func.count(User.id)).where(
                User.role == "admin",
                User.id != user.id,
            )
        )

        if not remaining_admins:
            raise HTTPException(400, "At least one admin must remain")

    note_ids = db.scalars(select(Note.id).where(Note.user_id == user.id)).all()

    db.query(Note).filter(Note.user_id == user.id).delete()
    db.query(Category).filter(Category.user_id == user.id).delete()
    db.query(ImportJob).filter(ImportJob.user_id == user.id).delete()
    db.delete(user)

    db.commit()

    analytics_store.purge_notes(note_ids)
    invalidate_analytics_cache(user.id)


# --------------------------------------------------
# CATEGORY OWNERSHIP VALIDATION
# --------------------------------------------------

def owned_category(db, category_id, user_id):

    if category_id is None:
        return

    category = db.get(Category, category_id)

    if not category or category.user_id != user_id:
        raise HTTPException(
            status_code=400,
            detail="Category not found",
        )


# --------------------------------------------------
# NOTES
# --------------------------------------------------

@app.get("/api/notes", response_model=list[NoteOut])
def list_notes(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):

    return db.scalars(
        select(Note)
        .where(
            Note.user_id == user.id,
            Note.deleted_at.is_(None),
        )
        .order_by(Note.created_at.desc())
    ).all()


@app.post("/api/notes", response_model=NoteOut, status_code=201)
def create_note(
    data: NoteIn,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):

    owned_category(db, data.category_id, user.id)

    note = Note(
        title=data.title.strip(),
        content=data.content,
        user_id=user.id,
        category_id=data.category_id,
    )

    db.add(note)
    db.commit()
    db.refresh(note)

    analytics_store.upsert_notes([note])
    invalidate_analytics_cache(user.id)

    return note


@app.put("/api/notes/{note_id}", response_model=NoteOut)
def update_note(
    note_id: int,
    data: NoteIn,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):

    note = db.scalar(
        select(Note).where(
            Note.id == note_id,
            Note.user_id == user.id,
            Note.deleted_at.is_(None),
        )
    )

    if not note:
        raise HTTPException(404, "Note not found")

    owned_category(db, data.category_id, user.id)

    note.title = data.title.strip()
    note.content = data.content
    note.category_id = data.category_id

    db.commit()
    db.refresh(note)

    analytics_store.upsert_notes([note])
    invalidate_analytics_cache(user.id)

    return note


@app.get("/api/notes/{note_id}", response_model=NoteOut)
def get_note(
    note_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):

    note = active_note(db, note_id, user.id)

    if not note:
        raise HTTPException(404, "Note not found")

    return note


@app.delete("/api/notes/{note_id}", status_code=204)
def trash_note(
    note_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):

    note = db.scalar(
        select(Note).where(
            Note.id == note_id,
            Note.user_id == user.id,
            Note.deleted_at.is_(None),
        )
    )

    if not note:
        raise HTTPException(404, "Note not found")

    note.deleted_at = datetime.now(timezone.utc)

    db.commit()

    analytics_store.upsert_notes([note])
    invalidate_analytics_cache(user.id)


def active_note(db, note_id, user_id):
    """The user's note if it exists and is not in the trash, else None."""
    return db.scalar(
        select(Note).where(
            Note.id == note_id,
            Note.user_id == user_id,
            Note.deleted_at.is_(None),
        )
    )


# --------------------------------------------------
# NOTE DRAFTS (editor autosave)
# --------------------------------------------------
# The editor saves its text here, debounced, while the user types. Drafts are
# invisible everywhere else until published (= "Save note"), so a refresh or
# crash loses nothing and half-written text never shows up in lists/analytics.

def owned_draft(db, draft_id, user_id):
    draft = db.get(NoteDraft, draft_id)
    if not draft or draft.user_id != user_id:
        raise HTTPException(404, "Draft not found")
    return draft


@app.put("/api/drafts", response_model=DraftOut)
def upsert_draft(
    data: DraftIn,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Create or update a draft: by id, else by note_id (one draft per note),
    else a new draft for a new note."""

    if data.note_id is not None and not active_note(db, data.note_id, user.id):
        raise HTTPException(404, "Note not found")

    owned_category(db, data.category_id, user.id)

    if data.id is not None:
        draft = owned_draft(db, data.id, user.id)
    elif data.note_id is not None:
        draft = db.scalar(select(NoteDraft).where(NoteDraft.note_id == data.note_id))
    else:
        draft = None

    if draft is None:
        draft = NoteDraft(user_id=user.id, note_id=data.note_id)
        db.add(draft)

    draft.title = data.title.strip()
    draft.content = data.content
    draft.category_id = data.category_id

    db.commit()
    db.refresh(draft)

    return draft


@app.get("/api/drafts/{draft_id}", response_model=DraftOut)
def get_draft(
    draft_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):

    return owned_draft(db, draft_id, user.id)


@app.post("/api/drafts/{draft_id}/publish", response_model=NoteOut)
def publish_draft(
    draft_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    """Turn the draft into a note (new) or apply it to its note (edit), and
    delete the draft in the same transaction."""

    draft = owned_draft(db, draft_id, user.id)

    # The category may have been removed since the draft was saved.
    owned_category(db, draft.category_id, user.id)

    if draft.note_id is None:
        note = Note(user_id=user.id)
        db.add(note)
    else:
        note = active_note(db, draft.note_id, user.id)
        if not note:
            raise HTTPException(404, "Note not found")

    note.title = draft.title
    note.content = draft.content
    note.category_id = draft.category_id

    db.delete(draft)
    db.commit()
    db.refresh(note)

    analytics_store.upsert_notes([note])
    invalidate_analytics_cache(user.id)

    return note


@app.delete("/api/drafts/{draft_id}", status_code=204)
def discard_draft(
    draft_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):

    draft = db.get(NoteDraft, draft_id)

    if draft and draft.user_id == user.id:
        db.delete(draft)
        db.commit()


# --------------------------------------------------
# TRASH
# --------------------------------------------------

@app.get("/api/trash", response_model=list[NoteOut])
def trash_list(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):

    return db.scalars(
        select(Note)
        .where(
            Note.user_id == user.id,
            Note.deleted_at.is_not(None),
        )
        .order_by(Note.deleted_at.desc())
    ).all()


@app.post("/api/trash/{note_id}/restore", response_model=NoteOut)
def restore_note(
    note_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):

    note = db.scalar(
        select(Note).where(
            Note.id == note_id,
            Note.user_id == user.id,
            Note.deleted_at.is_not(None),
        )
    )

    if not note:
        raise HTTPException(404, "Note not found in trash")

    note.deleted_at = None

    db.commit()
    db.refresh(note)

    analytics_store.upsert_notes([note])
    invalidate_analytics_cache(user.id)

    return note


@app.delete("/api/trash/{note_id}/permanent", status_code=204)
def permanent_delete(
    note_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):

    note = db.scalar(
        select(Note).where(
            Note.id == note_id,
            Note.user_id == user.id,
            Note.deleted_at.is_not(None),
        )
    )

    if not note:
        raise HTTPException(404, "Note not found in trash")

    note_id = note.id

    db.delete(note)
    db.commit()

    analytics_store.purge_notes([note_id])
    invalidate_analytics_cache(user.id)


# --------------------------------------------------
# CATEGORIES
# --------------------------------------------------

@app.get("/api/categories")
def categories(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):

    cache_key = categories_cache_key(user.id)

    try:
        cached = cache.get(cache_key)
        if cached is not None:
            return json.loads(cached)
    except redis.RedisError:
        pass

    rows = db.scalars(
        select(Category)
        .where(Category.user_id == user.id)
        .order_by(Category.name)
    ).all()

    result = [
        {
            "id": row.id,
            "user_id": row.user_id,
            "name": row.name,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in rows
    ]

    try:
        cache.setex(cache_key, CATEGORIES_CACHE_TTL, json.dumps(result))
    except redis.RedisError:
        pass

    return result


@app.post("/api/categories", status_code=201)
def create_category(
    data: CategoryIn,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):

    name = data.name.strip()

    existing = db.scalar(
        select(Category).where(
            Category.user_id == user.id,
            func.lower(Category.name) == name.lower(),
        )
    )

    if existing:
        raise HTTPException(409, "Category already exists")

    item = Category(
        user_id=user.id,
        name=name,
    )

    db.add(item)
    db.commit()
    db.refresh(item)

    try:
        cache.delete(categories_cache_key(user.id))
    except redis.RedisError:
        pass

    return item


# --------------------------------------------------
# ANALYTICS
# --------------------------------------------------

WEEKDAY_LABELS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
# Mon -> Sun, friendlier for a reading-left-to-right chart. Indexes into
# WEEKDAY_LABELS (Postgres day-of-week numbering, 0 = Sunday).
WEEKDAY_ORDER = [1, 2, 3, 4, 5, 6, 0]


@app.get("/api/analytics")
def analytics(
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):

    cache_key = analytics_cache_key(user.id, user.role == "admin")

    try:
        cached = cache.get(cache_key)
        if cached is not None:
            return json.loads(cached)
    except redis.RedisError:
        pass

    result = None

    # ClickHouse answers once its mirror has been synced from Postgres.
    # Until then, or if it errors, the original Postgres queries answer, so
    # the dashboard never shows empty or partial numbers.
    if analytics_store.try_sync(SessionLocal):
        try:
            result = analytics_from_clickhouse(db, user)
        except Exception as exc:
            analytics_store.mark_down(exc)

    if result is None:
        result = analytics_from_postgres(db, user)

    try:
        cache.setex(cache_key, ANALYTICS_CACHE_TTL, json.dumps(result))
    except redis.RedisError:
        pass

    return result


@app.post("/api/analytics/resync")
def analytics_resync(
    db: Session = Depends(get_db),
    admin: User = Depends(admin_user),
):
    """Rebuild the ClickHouse mirror from Postgres (e.g. after editing notes
    directly in the database). Read-only on Postgres."""

    try:
        summary = analytics_store.sync_from_postgres(db)
    except Exception as exc:
        raise HTTPException(503, f"ClickHouse sync failed: {exc}")

    invalidate_all_analytics_cache()

    return summary


def analytics_windows():
    today_start = datetime.now(timezone.utc).replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )

    return {
        "today_start": today_start,
        "since_30d": today_start - timedelta(days=29),
        "since_12w": today_start - timedelta(weeks=12),
        "since_90d": today_start - timedelta(days=90),
        "since_365d": today_start - timedelta(days=365),
    }


def analytics_from_clickhouse(db: Session, user: User) -> dict:
    """Same response shape as analytics_from_postgres. The note aggregations
    run in ClickHouse; category and user names come from Postgres, which
    owns those (small) tables."""

    is_admin = user.role == "admin"
    raw = analytics_store.query_analytics(
        None if is_admin else user.id,
        **analytics_windows(),
    )

    # Category distribution: a note counts toward a category only when the
    # category belongs to the note's owner, matching the Postgres join.
    category_ids = {row[1] for row in raw["categories"]}
    categories_by_id = {
        row.id: row
        for row in db.execute(
            select(Category.id, Category.user_id, Category.name)
            .where(Category.id.in_(category_ids))
        )
    } if category_ids else {}

    # Merged by name: in the admin view several users can each have their
    # own "Kubernetes" category, which should show as one bar.
    counts_by_name = {}
    for owner_id, category_id, count in raw["categories"]:
        category = categories_by_id.get(category_id)
        if category and category.user_id == owner_id:
            counts_by_name[category.name] = counts_by_name.get(category.name, 0) + count

    category_distribution = [
        {"category": name, "count": count}
        for name, count in sorted(counts_by_name.items(), key=lambda item: -item[1])
    ]

    # ClickHouse numbers weekdays 1 (Mon) .. 7 (Sun); % 7 maps to 0 = Sunday.
    weekday_counts = {int(dow) % 7: count for dow, count in raw["weekday"]}

    running_total = raw["growth_baseline"]
    cumulative_rows = []
    for month, count in raw["monthly"]:
        running_total += count
        cumulative_rows.append({"month": month, "total": running_total})

    user_activity = []
    if is_admin:
        per_user = {row[0]: (row[1], row[2]) for row in raw["per_user"]}
        users = db.execute(select(User.id, User.username).order_by(User.username)).all()
        user_activity = sorted(
            (
                {
                    "username": u.username,
                    "count": per_user.get(u.id, (0, 0))[0],
                    "trash_count": per_user.get(u.id, (0, 0))[1],
                }
                for u in users
            ),
            key=lambda item: item["count"],
            reverse=True,
        )

    return {
        "total_notes": raw["total_notes"],
        "created_today": raw["created_today"],
        "trash_count": raw["trash_count"],
        "category_distribution": category_distribution,
        "daily_activity": [
            {"date": str(day), "count": count} for day, count in raw["daily"]
        ],
        "weekly_activity": [
            {"week": str(week), "count": count} for week, count in raw["weekly"]
        ],
        "monthly_activity": [
            {"month": month, "count": count} for month, count in raw["monthly"]
        ],
        "weekday_activity": [
            {"day": WEEKDAY_LABELS[d], "count": weekday_counts.get(d, 0)}
            for d in WEEKDAY_ORDER
        ],
        "cumulative_activity": cumulative_rows,
        "user_activity": user_activity,
        "source": "clickhouse",
    }


def analytics_from_postgres(db: Session, user: User) -> dict:
    """Original Postgres implementation, kept as the fallback."""

    owner_filter = (
        True
        if user.role == "admin"
        else Note.user_id == user.id
    )

    # Total active notes
    active = select(
        func.count(Note.id)
    ).where(
        owner_filter,
        Note.deleted_at.is_(None),
    )

    # Notes in trash
    deleted = select(
        func.count(Note.id)
    ).where(
        owner_filter,
        Note.deleted_at.is_not(None),
    )

    today_start = datetime.now(timezone.utc).replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )

    # Notes created today
    today = select(
        func.count(Note.id)
    ).where(
        owner_filter,
        Note.deleted_at.is_(None),
        Note.created_at >= today_start,
    )

    # Category distribution
    category_rows = db.execute(
        select(
            Category.name,
            func.count(Note.id),
        )
        .join(
            Note,
            (Note.category_id == Category.id)
            & (Note.user_id == Category.user_id),
        )
        .where(
            owner_filter,
            Note.deleted_at.is_(None),
        )
        .group_by(Category.name)
        .order_by(func.count(Note.id).desc())
    ).all()

    # Daily activity: last 30 days
    day_expr = func.date(Note.created_at)

    daily_rows = db.execute(
        select(
            day_expr,
            func.count(Note.id),
        )
        .where(
            owner_filter,
            Note.deleted_at.is_(None),
            Note.created_at >= today_start - timedelta(days=29),
        )
        .group_by(day_expr)
        .order_by(day_expr)
    ).all()

    # Monthly activity: last 365 days
    # Use the exact same SQL expression in SELECT/GROUP BY/ORDER BY.
    month_expr = func.to_char(
        Note.created_at,
        literal_column("'YYYY-MM'"),
    )

    monthly_rows = db.execute(
        select(
            month_expr,
            func.count(Note.id),
        )
        .where(
            owner_filter,
            Note.deleted_at.is_(None),
            Note.created_at >= today_start - timedelta(days=365),
        )
        .group_by(month_expr)
        .order_by(month_expr)
    ).all()

    # Weekly activity: last 12 weeks, bucketed to each week's Monday.
    week_expr = func.to_char(
        func.date_trunc(literal_column("'week'"), Note.created_at),
        literal_column("'YYYY-MM-DD'"),
    )

    weekly_rows = db.execute(
        select(
            week_expr,
            func.count(Note.id),
        )
        .where(
            owner_filter,
            Note.deleted_at.is_(None),
            Note.created_at >= today_start - timedelta(weeks=12),
        )
        .group_by(week_expr)
        .order_by(week_expr)
    ).all()

    # Weekday activity: which day of the week is busiest, last 90 days.
    dow_expr = extract("dow", Note.created_at)

    weekday_rows = db.execute(
        select(
            dow_expr,
            func.count(Note.id),
        )
        .where(
            owner_filter,
            Note.deleted_at.is_(None),
            Note.created_at >= today_start - timedelta(days=90),
        )
        .group_by(dow_expr)
    ).all()

    weekday_counts = {int(row[0]): row[1] for row in weekday_rows}

    # Notes growth: cumulative total across the last 12 months, starting
    # from the count of notes that already existed before that window.
    growth_baseline = db.scalar(
        select(func.count(Note.id)).where(
            owner_filter,
            Note.deleted_at.is_(None),
            Note.created_at < today_start - timedelta(days=365),
        )
    ) or 0

    running_total = growth_baseline
    cumulative_rows = []
    for row in monthly_rows:
        running_total += row[1]
        cumulative_rows.append({"month": row[0], "total": running_total})

    # User activity (admin only): active vs. trashed notes per user.
    user_rows = []

    if user.role == "admin":

        user_rows = db.execute(
            select(
                User.username,
                func.count(Note.id).filter(Note.deleted_at.is_(None)),
                func.count(Note.id).filter(Note.deleted_at.is_not(None)),
            )
            .outerjoin(
                Note,
                Note.user_id == User.id,
            )
            .group_by(User.id, User.username)
            .order_by(func.count(Note.id).filter(Note.deleted_at.is_(None)).desc())
        ).all()

    result = {
        "total_notes": db.scalar(active) or 0,
        "created_today": db.scalar(today) or 0,
        "trash_count": db.scalar(deleted) or 0,

        "category_distribution": [
            {
                "category": row[0],
                "count": row[1],
            }
            for row in category_rows
        ],

        "daily_activity": [
            {
                "date": str(row[0]),
                "count": row[1],
            }
            for row in daily_rows
        ],

        "weekly_activity": [
            {
                "week": row[0],
                "count": row[1],
            }
            for row in weekly_rows
        ],

        "monthly_activity": [
            {
                "month": row[0],
                "count": row[1],
            }
            for row in monthly_rows
        ],

        "weekday_activity": [
            {
                "day": WEEKDAY_LABELS[d],
                "count": weekday_counts.get(d, 0),
            }
            for d in WEEKDAY_ORDER
        ],

        "cumulative_activity": cumulative_rows,

        "user_activity": [
            {
                "username": row[0],
                "count": row[1],
                "trash_count": row[2],
            }
            for row in user_rows
        ],

        "source": "postgres",
    }

    return result


# --------------------------------------------------
# KAFKA BULK IMPORT
# --------------------------------------------------

@app.post("/api/import", status_code=202)
async def import_notes(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):

    raw = (await file.read()).decode("utf-8-sig")

    try:

        if file.filename and file.filename.lower().endswith(".csv"):
            rows = list(
                csv.DictReader(io.StringIO(raw))
            )
        else:
            rows = json.loads(raw)

    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(
            status_code=400,
            detail="Invalid CSV or JSON file",
        )

    if not isinstance(rows, list) or len(rows) > 10000:
        raise HTTPException(
            status_code=400,
            detail="Upload a JSON array or CSV with at most 10,000 rows",
        )

    cleaned = []

    for row in rows:

        if not isinstance(row, dict):
            continue

        title = str(row.get("title", "")).strip()

        if title:

            cleaned.append({
                "title": title[:120],
                "content": str(row.get("content", ""))[:5000],
            })

    job_id = str(uuid.uuid4())

    job = ImportJob(
        id=job_id,
        user_id=user.id,
        status="queued",
        total=len(cleaned),
    )

    db.add(job)
    db.commit()

    try:

        publish_import(
            job_id,
            user.id,
            cleaned,
        )

    except Exception:

        job.status = "failed"
        db.commit()

        raise HTTPException(
            status_code=503,
            detail="Kafka unavailable; import job was not queued",
        )

    return {
        "job_id": job_id,
        "status": "queued",
        "total": len(cleaned),
    }


@app.get("/api/import/{job_id}")
def import_status(
    job_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):

    job = db.get(ImportJob, job_id)

    if not job or job.user_id != user.id:
        raise HTTPException(
            status_code=404,
            detail="Import job not found",
        )

    # The worker mirrors live progress into Redis as it processes each batch,
    # so a fast-polling frontend sees up-to-the-second numbers without this
    # endpoint hammering Postgres. Postgres remains the source of truth and
    # is what already answered the ownership check above.
    cached = get_cached_import_job(job_id)

    if cached:
        return {
            "job_id": job.id,
            "status": cached.get("status", job.status),
            "total": int(cached.get("total", job.total)),
            "processed": int(cached.get("processed", job.processed)),
            "failed": int(cached.get("failed", job.failed)),
        }

    return {
        "job_id": job.id,
        "status": job.status,
        "total": job.total,
        "processed": job.processed,
        "failed": job.failed,
    }
