"""Add a large set of realistic DevOps study notes spread across the past year,
so the analytics dashboard has meaningful daily/weekly/monthly trends.

Each note is about one concrete subtopic (e.g. Kubernetes > Pods > Init
containers, Docker > Volumes > Bind mounts) and is written in one of several
styles (key points, cheat sheet, interview prep, troubleshooting, revision).

Purely additive: existing notes and categories are never modified. Seeded
notes are recognisable by the " › " separator in their title, which is what
--remove uses to delete them again.

Run inside the backend container:
    python -m app.seed_bulk_notes                # add 5000 notes
    python -m app.seed_bulk_notes --count 2000   # add a different amount
    python -m app.seed_bulk_notes --remove       # delete only the notes this script added
"""

import argparse
import math
import os
import random
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, insert, select

from . import analytics_store
from .cache import invalidate_all_analytics_cache
from .database import SessionLocal
from .models import Category, Note, User
from .seed_content import CONTENT
from .seed_data import SEED_USER_CATEGORIES

MARKER = " › "  # only titles generated here contain this
DAYS = 365

# owner -> (share of notes, categories, how many days ago they started).
# Team accounts and their categories come from seed_data.SEED_USER_CATEGORIES
# (Devops, Dev-team, QA-team, Margi, Cloud); admin is ADMIN_USERNAME.
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "admin")
_TEAM_START_DAYS = [300, 240, 180, 120, 90]
_TEAM_SHARE = 0.50 / len(SEED_USER_CATEGORIES)

OWNERS = {
    ADMIN_USERNAME: (0.50, list(CONTENT), DAYS),
    **{
        username: (_TEAM_SHARE, categories, _TEAM_START_DAYS[i % len(_TEAM_START_DAYS)])
        for i, (username, categories) in enumerate(SEED_USER_CATEGORIES.items())
    },
}

TRASH_RATE = 0.04


# --------------------------------------------------
# NOTE BODIES
# --------------------------------------------------

def bullets(items):
    return "\n".join(f"- {item}" for item in items)


def key_points(cat, topic, s):
    return (f"{s['summary']}\n\nKey points:\n{bullets(s['points'])}\n\n"
            f"Example:\n{s['command']}\n\nWatch out: {s['pitfall']}")


def cheat_sheet(cat, topic, s):
    return (f"{cat} / {topic}: {s['name']}\n\nCommands / config:\n{s['command']}\n\n"
            f"Remember:\n{bullets(s['points'][:3])}")


def interview_prep(cat, topic, s):
    return (f"Q: Explain {s['name'].lower()} ({topic}). Why does it matter?\nA: {s['summary']}\n\n"
            f"Q: Which important details should you mention?\nA:\n{bullets(s['points'])}\n\n"
            f"Q: What is a common mistake?\nA: {s['pitfall']}")


def troubleshooting(cat, topic, s):
    return (f"Problem seen: {s['pitfall']}\n\nThings to check:\n{bullets(s['points'])}\n\n"
            f"Commands used:\n{s['command']}")


def revision(cat, topic, s):
    numbered = "\n".join(f"{i}. {p}" for i, p in enumerate(s["points"], 1))
    return f"Quick revision: {s['summary']}\n\n{numbered}\n\nTip: {s['pitfall']}"


STYLES = {
    "Key points": key_points,
    "Cheat sheet": cheat_sheet,
    "Interview prep": interview_prep,
    "Troubleshooting": troubleshooting,
    "Revision": revision,
}


# --------------------------------------------------
# DATES
# --------------------------------------------------

def day_weights(rng, start_days_ago):
    """Weight for each of the last DAYS days (index 0 = DAYS-1 days ago,
    last index = today): weekdays busier than weekends, activity growing
    towards the present, monthly ups and downs, and a few study sprints."""
    today = datetime.now(timezone.utc).date()
    sprints = {rng.randrange(0, DAYS - 7) for _ in range(5)}
    weights = []
    for i in range(DAYS):
        day = today - timedelta(days=DAYS - 1 - i)
        days_ago = DAYS - 1 - i
        if days_ago > start_days_ago:
            weights.append(0.0)
            continue
        weekday = [1.0, 1.1, 1.05, 1.0, 0.85, 0.45, 0.35][day.weekday()]
        growth = 0.5 + 1.0 * (i / DAYS)                    # recent months busier
        season = 1 + 0.35 * math.sin(i / DAYS * 2 * math.pi * 3)  # ups and downs
        sprint = 2.5 if any(s <= i < s + 7 for s in sprints) else 1.0
        noise = rng.uniform(0.6, 1.4)
        weights.append(weekday * growth * season * sprint * noise)
    return weights


def random_time(rng, day, now):
    hour = rng.choices(range(24), weights=[1, 1, 1, 1, 1, 2, 3, 5, 8, 10, 11, 11,
                                            9, 10, 11, 11, 10, 9, 8, 7, 6, 5, 3, 2])[0]
    ts = datetime(day.year, day.month, day.day, hour, rng.randrange(60), rng.randrange(60),
                  tzinfo=timezone.utc)
    if ts > now:  # today: never in the future
        ts = now - timedelta(minutes=rng.randrange(1, 240))
    return ts


# --------------------------------------------------
# SEED / REMOVE
# --------------------------------------------------

def get_or_create_category(db, user_id, name):
    category = db.scalar(
        select(Category).where(Category.user_id == user_id, func.lower(Category.name) == name.lower())
    )
    if not category:
        category = Category(user_id=user_id, name=name)
        db.add(category)
        db.flush()
    return category.id


def seed(db, count):
    if db.scalar(select(func.count(Note.id)).where(Note.title.contains(MARKER))):
        print("Bulk notes already present (titles containing ' › '). Run with --remove first to re-seed.")
        return 0

    rng = random.Random(20261221)
    now = datetime.now(timezone.utc)
    today = now.date()
    rows = []

    for username, (share, categories, start_days_ago) in OWNERS.items():
        user = db.scalar(select(User).where(User.username == username))
        if not user:
            print(f"skip {username}: user not found")
            continue

        n = round(count * share)
        cat_ids = {name: get_or_create_category(db, user.id, name) for name in categories}
        pool = [
            (cat, topic, sub, style)
            for cat in categories
            for topic, subs in CONTENT[cat].items()
            for sub in subs
            for style in STYLES
        ]
        weights = day_weights(rng, start_days_ago)
        # Keep "today" visible on the dashboard: a few notes created today.
        days = rng.choices(range(DAYS), weights=weights, k=n - max(2, n // 150))
        days += [DAYS - 1] * (n - len(days))

        rng.shuffle(pool)
        for idx, day_index in enumerate(days):
            cat, topic, sub, style = pool[idx % len(pool)]
            created = random_time(rng, today - timedelta(days=DAYS - 1 - day_index), now)
            deleted = None
            if rng.random() < TRASH_RATE:
                deleted = min(created + timedelta(days=rng.uniform(0.1, 20)), now - timedelta(minutes=1))
            rows.append({
                "user_id": user.id,
                "category_id": cat_ids[cat],
                "title": f"{topic}{MARKER}{sub['name']} — {style}"[:120],
                "content": STYLES[style](cat, topic, sub),
                "created_at": created,
                "deleted_at": deleted,
            })
        print(f"{username:10} {n:5} notes across {len(categories)} categories, from {start_days_ago} days ago")

    for start in range(0, len(rows), 1000):
        db.execute(insert(Note), rows[start:start + 1000])
    db.commit()
    return len(rows)


def remove(db):
    result = db.execute(delete(Note).where(Note.title.contains(MARKER)))
    db.commit()
    return result.rowcount


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--count", type=int, default=5000)
    parser.add_argument("--remove", action="store_true", help="delete only the notes this script added")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        if args.remove:
            print(f"Removed {remove(db)} bulk-seeded notes.")
        else:
            print(f"Added {seed(db, args.count)} notes.")
    finally:
        db.close()

    # Notes were written straight to Postgres: refresh ClickHouse and caches.
    if analytics_store.try_sync(SessionLocal, force=True):
        invalidate_all_analytics_cache()


if __name__ == "__main__":
    main()
