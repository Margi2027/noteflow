import random

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from .models import Category, Note, User
from .security import hash_password
from .seed_content import CONTENT

# Team accounts and the categories each one works in. These match the
# users managed from the UI (Users page). Used by:
#   - seed_dummy_users / seed_dummy_user_notes (fresh install), and
#   - seed_bulk_notes / seed_concept_notes (large demo data sets).
# Category names must be keys of app.seed_content.CONTENT.
# The admin account itself comes from ADMIN_USERNAME and is not listed here.
SEED_USER_CATEGORIES = {
    "Devops":   ["Kubernetes", "Docker", "Monitoring & Observability"],
    "Dev-team": ["AWS", "Terraform", "Networking"],
    "QA-team":  ["Linux", "Networking", "Docker"],
    "Margi":    ["Databases", "Monitoring & Observability", "Kubernetes"],
    "Cloud":    ["Git & CI/CD", "Terraform", "AWS"],
}

# Temporary password for accounts created on a fresh install only;
# change it from the Users page. Existing accounts are never touched.
SEED_USER_PASSWORD = "DemoUser@123"

SEED_USERS = [
    {"username": username, "password": SEED_USER_PASSWORD}
    for username in SEED_USER_CATEGORIES
]

# Dummy workspace data, created once for a brand new admin account so the
# app never opens empty on a fresh install.
SEED_CATEGORIES = {
    "Docker": [
        "Docker images", "Docker containers", "Dockerfile basics",
        "Docker volumes", "Docker bind mounts", "Docker networking",
        "Docker Compose", "Container lifecycle", "Image layers",
        "Multi-stage builds",
    ],
    "Kubernetes": [
        "Kubernetes architecture", "Pods", "Deployments",
        "ReplicaSets", "Services", "ConfigMaps",
        "Secrets", "Namespaces", "Persistent Volumes",
        "Liveness probes",
    ],
    "Linux": [
        "Linux filesystem", "Linux permissions", "File ownership",
        "Process management", "System services", "Systemd",
        "Disk usage", "Shell scripting", "Cron jobs",
        "Log management",
    ],
    "Git & CI/CD": [
        "Git fundamentals", "Git branches", "Git rebase",
        "Pull requests", "GitHub Actions", "CI pipelines",
        "CD pipelines", "Deployment strategies", "Pipeline secrets",
        "Branch protection",
    ],
    "DevOps": [
        "DevOps fundamentals", "Infrastructure as Code",
        "Terraform basics", "Monitoring fundamentals",
        "Prometheus", "Grafana dashboards", "Centralized logging",
        "Incident management", "Load balancing", "Nginx configuration",
    ],
}

def note_body(topic, category):
    return (
        f"Topic: {topic}\n\n"
        f"Category: {category}\n\n"
        "Overview:\n"
        f"This note covers {topic.lower()} and its role in "
        "real-world DevOps environments.\n\n"
        "Key learning points:\n"
        "1. Understand the fundamentals.\n"
        "2. Learn the practical implementation.\n"
        "3. Identify common production issues.\n"
        "4. Practice troubleshooting.\n"
        "5. Follow security and operational best practices.\n"
    )


def spread_timestamps(count, rng, span_days=75, recent_span_days=14, recent_weight=0.55):
    """Pick `count` created_at timestamps spread across the last
    `span_days`, weighted toward the most recent `recent_span_days` and
    thinned out on weekends, so activity charts (daily/weekly/monthly,
    weekday-of-week, cumulative growth) show a realistic, varied shape
    instead of a single flat spike on "today".
    """

    now = datetime.now(timezone.utc)
    timestamps = []

    for _ in range(count):
        if rng.random() < recent_weight:
            days_ago = rng.uniform(0, recent_span_days)
        else:
            days_ago = rng.uniform(0, span_days)

        candidate = now - timedelta(days=days_ago)

        # Thin out weekend activity so "Most active days" has a shape.
        if candidate.weekday() >= 5 and rng.random() < 0.6:
            days_ago = rng.uniform(0, span_days)
            candidate = now - timedelta(days=days_ago)

        candidate = candidate.replace(
            hour=rng.randint(8, 19),
            minute=rng.randint(0, 59),
            second=rng.randint(0, 59),
            microsecond=0,
        )
        timestamps.append(candidate)

    timestamps.sort()
    return timestamps


def _maybe_trash(note, created_at, rng, max_delay_days=15):
    """Trash a note a few days after it was created, never in the future."""

    deleted_at = created_at + timedelta(
        days=rng.randint(1, max_delay_days),
        hours=rng.randint(0, 23),
    )
    now = datetime.now(timezone.utc)
    note.deleted_at = deleted_at if deleted_at < now else now - timedelta(
        hours=rng.randint(1, 48)
    )


def seed_dummy_data(db, user):
    """Populate `user`'s workspace with sample categories and notes.

    Idempotent and additive: skipped if the user already has any notes,
    so it never duplicates data or clobbers anything real on a restart.
    A stray category with no notes yet (e.g. created while exploring the
    app) does not block seeding.
    """

    has_notes = db.scalar(
        select(Note.id).where(Note.user_id == user.id)
    )

    if has_notes:
        return

    rng = random.Random(20261219)

    entries = []
    for category_name, topics in SEED_CATEGORIES.items():
        category = Category(user_id=user.id, name=category_name)
        db.add(category)
        db.flush()

        for topic in topics:
            entries.append((category, topic))

    timestamps = spread_timestamps(len(entries), rng, span_days=75)
    trash_indices = set(rng.sample(range(len(entries)), k=5))

    for i, ((category, topic), created_at) in enumerate(zip(entries, timestamps)):
        note = Note(
            title=f"{topic} - Practical Guide",
            content=note_body(topic, category.name),
            user_id=user.id,
            category_id=category.id,
            created_at=created_at,
        )

        if i in trash_indices:
            _maybe_trash(note, created_at, rng)

        db.add(note)

    db.commit()


def seed_dummy_users(db):
    """Create a few sample non-admin accounts.

    Skipped if any non-admin user already exists, so it never
    duplicates accounts on a restart.
    """

    has_users = db.scalar(
        select(User.id).where(User.role != "admin")
    )

    if has_users:
        return

    for spec in SEED_USERS:
        db.add(User(
            username=spec["username"],
            password_hash=hash_password(spec["password"]),
            role="user",
        ))

    db.commit()


def seed_dummy_user_notes(db):
    """Give each team account notes in its own categories
    (SEED_USER_CATEGORIES), one note per topic of each category.

    Idempotent per account: skipped for any account that already has
    notes, so it never duplicates data on a restart. A category the user
    already created (same name, case-insensitive) is reused.
    """

    rng = random.Random(918227364)

    for username, category_names in SEED_USER_CATEGORIES.items():
        owner = db.scalar(select(User).where(User.username == username))
        if not owner:
            continue

        has_notes = db.scalar(
            select(Note.id).where(Note.user_id == owner.id)
        )
        if has_notes:
            continue

        entries = []
        for category_name in category_names:
            category = db.scalar(
                select(Category).where(
                    Category.user_id == owner.id,
                    func.lower(Category.name) == category_name.lower(),
                )
            )
            if not category:
                category = Category(user_id=owner.id, name=category_name)
                db.add(category)
                db.flush()

            for topic in CONTENT[category_name]:
                entries.append((category, topic))

        timestamps = spread_timestamps(len(entries), rng, span_days=55)
        trash_count = max(1, len(entries) // 6)
        trash_indices = set(rng.sample(range(len(entries)), k=trash_count))

        for i, ((category, topic), created_at) in enumerate(zip(entries, timestamps)):
            note = Note(
                title=f"{category.name}: {topic} - Practical Guide",
                content=note_body(topic, category.name),
                user_id=owner.id,
                category_id=category.id,
                created_at=created_at,
            )

            if i in trash_indices:
                _maybe_trash(note, created_at, rng, max_delay_days=10)

            db.add(note)

    db.commit()
