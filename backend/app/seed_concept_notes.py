"""Add concept-based study notes (default 15,000) spread across the past year.

Content lives in app/seed_concepts/: per category, groups of concepts such
as Kubernetes > Core concepts > Control plane, each with a definition, the
important points, a real command and a common pitfall. Two kinds of notes
are generated:

* one note per concept, in a style (key points, revision, interview prep,
  cheat sheet, troubleshooting), titled "Kubernetes · Core concepts ·
  Control plane — Key points";
* one overview note per group listing every concept with its one-line
  meaning, titled "Kubernetes · Core concepts — Overview".

Purely additive. Generated titles contain " · ", which --remove uses to
delete exactly these notes again.

Run inside the backend container:
    python -m app.seed_concept_notes                 # add 15000 notes
    python -m app.seed_concept_notes --count 3000
    python -m app.seed_concept_notes --target-total 10000   # add just enough for 10000 active notes
    python -m app.seed_concept_notes --remove
"""

import argparse
import math
import random
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, insert, select

from . import analytics_store
from .cache import invalidate_all_analytics_cache
from .database import SessionLocal
from .models import Note, User
from .seed_bulk_notes import DAYS, OWNERS, TRASH_RATE, day_weights, get_or_create_category, random_time
from .seed_concepts import CONCEPTS

MARKER = " · "
MAX_CONTENT = 5000


# --------------------------------------------------
# NOTE BODIES
# --------------------------------------------------

def _bullets(items):
    return "\n".join(f"- {item}" for item in items)


def key_points(cat, group, c):
    body = f"{c['definition']}\n\nImportant points:\n{_bullets(c['points'])}"
    if c["command"]:
        body += f"\n\nExample:\n{c['command']}"
    if c["pitfall"]:
        body += f"\n\nWatch out: {c['pitfall']}"
    return body


def revision(cat, group, c):
    numbered = "\n".join(f"{i}. {p}" for i, p in enumerate(c["points"], 1))
    body = f"{c['name']}: {c['definition']}\n\n{numbered}"
    if c["pitfall"]:
        body += f"\n\nRemember: {c['pitfall']}"
    return body


def interview_prep(cat, group, c):
    body = (f"Q: What is {c['name']} in {cat}?\nA: {c['definition']}\n\n"
            f"Q: What are the important details?\nA:\n{_bullets(c['points'])}")
    if c["pitfall"]:
        body += f"\n\nQ: What mistake do people make with it?\nA: {c['pitfall']}"
    return body


def cheat_sheet(cat, group, c):
    return (f"{cat} / {group} / {c['name']}\n\nCommands / config:\n{c['command']}\n\n"
            f"Key facts:\n{_bullets(c['points'][:3])}")


def troubleshooting(cat, group, c):
    body = f"Common problem: {c['pitfall']}\n\nWhat to know:\n{_bullets(c['points'])}"
    if c["command"]:
        body += f"\n\nCommands to check:\n{c['command']}"
    return body


# (style name, builder, requirement)
STYLES = [
    ("Key points", key_points, None),
    ("Revision", revision, None),
    ("Interview prep", interview_prep, None),
    ("Cheat sheet", cheat_sheet, "command"),
    ("Troubleshooting", troubleshooting, "pitfall"),
]


def overview(cat, group, concepts):
    lines = [f"{group} ({cat})", "", "Learn every item:"]
    for c in concepts:
        first_sentence = c["definition"].split(". ")[0].rstrip(".")
        lines.append(f"- {c['name']}: {first_sentence}.")
    body = "\n".join(lines)
    return body if len(body) <= MAX_CONTENT else body[:MAX_CONTENT - 3].rsplit("\n", 1)[0] + "\n..."


def note_pool(categories):
    """Every distinct (title, content, category) note for these categories."""
    pool = []
    for cat in categories:
        for group, concepts in CONCEPTS.get(cat, {}).items():
            pool.append((f"{cat}{MARKER}{group} — Overview", overview(cat, group, concepts), cat))
            for c in concepts:
                for style, build, needs in STYLES:
                    if needs and not c[needs]:
                        continue
                    title = f"{cat}{MARKER}{group}{MARKER}{c['name']} — {style}"[:120]
                    pool.append((title, build(cat, group, c)[:MAX_CONTENT], cat))
    return pool


# --------------------------------------------------
# SEED / REMOVE
# --------------------------------------------------

def split_by_share(count):
    """Split count across OWNERS by share so the parts add up exactly."""
    parts = {u: int(count * spec[0]) for u, spec in OWNERS.items()}
    for username in list(OWNERS)[: count - sum(parts.values())]:
        parts[username] += 1
    return parts


def seed(db, count=None, target_total=None):
    if db.scalar(select(func.count(Note.id)).where(Note.title.contains(MARKER))):
        print("Concept notes already present (titles containing ' · '). Run with --remove first to re-seed.")
        return 0

    if target_total is not None:
        active_now = db.scalar(select(func.count(Note.id)).where(Note.deleted_at.is_(None)))
        active_needed = target_total - active_now
        if active_needed <= 0:
            print(f"Already {active_now} active notes, nothing to add.")
            return 0
        count = math.ceil(active_needed / (1 - TRASH_RATE))
        trash_count = count - active_needed
        print(f"{active_now} active notes now -> adding {count} ({trash_count} of them in trash) to reach {target_total}")
    else:
        trash_count = round(count * TRASH_RATE)

    rng = random.Random(20261222)
    now = datetime.now(timezone.utc)
    today = now.date()
    rows = []
    shares = split_by_share(count)

    for username, (share, categories, start_days_ago) in OWNERS.items():
        user = db.scalar(select(User).where(User.username == username))
        if not user:
            print(f"skip {username}: user not found")
            continue

        n = shares[username]
        cat_ids = {name: get_or_create_category(db, user.id, name) for name in categories}
        pool = note_pool(categories)
        rng.shuffle(pool)

        weights = day_weights(rng, start_days_ago)
        days = rng.choices(range(DAYS), weights=weights, k=n - max(2, n // 150))
        days += [DAYS - 1] * (n - len(days))  # a few created today

        for idx, day_index in enumerate(days):
            title, content, cat = pool[idx % len(pool)]
            created = random_time(rng, today - timedelta(days=DAYS - 1 - day_index), now)
            rows.append({
                "user_id": user.id,
                "category_id": cat_ids[cat],
                "title": title,
                "content": content,
                "created_at": created,
                "deleted_at": None,
            })
        print(f"{username:10} {n:5} notes from {len(pool)} distinct notes in {len(categories)} categories")

    # Exactly trash_count notes go to the trash (keeps --target-total exact).
    for row in rng.sample(rows, k=min(trash_count, len(rows))):
        row["deleted_at"] = min(row["created_at"] + timedelta(days=rng.uniform(0.1, 20)),
                                now - timedelta(minutes=1))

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
    parser.add_argument("--count", type=int, default=15_000)
    parser.add_argument("--target-total", type=int, help="add just enough notes to reach this many active notes")
    parser.add_argument("--remove", action="store_true", help="delete only the notes this script added")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        if args.remove:
            print(f"Removed {remove(db)} concept notes.")
        else:
            print(f"Added {seed(db, args.count, args.target_total)} notes.")
    finally:
        db.close()

    if analytics_store.try_sync(SessionLocal, force=True):
        invalidate_all_analytics_cache()


if __name__ == "__main__":
    main()
