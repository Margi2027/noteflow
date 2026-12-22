"""One-off maintenance script: spread the existing admin demo notes'
created_at/deleted_at across the last ~75 days instead of all sitting on
a single day, and backfill notes for the sample non-admin accounts.

Safe to run more than once: the admin backfill only touches notes that
match the seeded demo titles, and the per-user seeding is the normal
idempotent seed_dummy_user_notes (skipped for any account that already
has notes).

Run inside the backend container:
    python -m app.backfill_demo_dates
"""

import random

from sqlalchemy import select

from . import analytics_store
from .cache import invalidate_all_analytics_cache
from .database import get_db, SessionLocal
from .models import Note, User
from .seed_data import SEED_CATEGORIES, spread_timestamps, _maybe_trash, seed_dummy_user_notes


def backfill_admin_notes(db, admin):
    demo_titles = {
        f"{topic} - Practical Guide"
        for topics in SEED_CATEGORIES.values()
        for topic in topics
    }

    notes = db.scalars(
        select(Note).where(
            Note.user_id == admin.id,
            Note.title.in_(demo_titles),
        )
    ).all()

    if not notes:
        print("No matching admin demo notes found, skipping.")
        return

    rng = random.Random(20261219)
    timestamps = spread_timestamps(len(notes), rng, span_days=75)
    trash_indices = set(rng.sample(range(len(notes)), k=min(5, len(notes))))

    for i, (note, created_at) in enumerate(zip(notes, timestamps)):
        note.created_at = created_at
        note.deleted_at = None
        if i in trash_indices:
            _maybe_trash(note, created_at, rng)

    db.commit()
    print(f"Backfilled created_at/deleted_at for {len(notes)} admin notes.")


def main():
    db = next(get_db())
    try:
        admin = db.scalar(select(User).where(User.role == "admin"))
        if admin:
            backfill_admin_notes(db, admin)

        seed_dummy_user_notes(db)
        print("Seeded notes for sample non-admin accounts (if they had none).")
    finally:
        db.close()

    # This script edits Postgres directly, so refresh the ClickHouse mirror.
    if analytics_store.try_sync(SessionLocal, force=True):
        invalidate_all_analytics_cache()


if __name__ == "__main__":
    main()
