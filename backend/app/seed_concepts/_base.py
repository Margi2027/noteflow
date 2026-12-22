"""Shared helper for concept content files.

Each category file defines:
    CATEGORY = "Kubernetes"
    GROUPS = {"Core concepts": [C(...), ...], ...}
"""


def C(name, definition, points, command="", pitfall=""):
    """One concept.

    name:       short concept name, e.g. "Control plane"
    definition: 1-2 sentences saying exactly what it is
    points:     3-5 important, specific facts (no filler)
    command:    a real command / config snippet, or "" for pure concepts
    pitfall:    one common mistake or gotcha, or ""
    """
    return {"name": name, "definition": definition, "points": points,
            "command": command, "pitfall": pitfall}


def validate(category, groups):
    """Raise if the content breaks the expected shape. Returns concept count."""
    assert isinstance(category, str) and category
    assert isinstance(groups, dict) and groups
    total = 0
    for group, concepts in groups.items():
        assert concepts, f"{category}/{group} is empty"
        names = set()
        for c in concepts:
            where = f"{category}/{group}/{c.get('name')}"
            assert c["name"] and c["name"] not in names, f"duplicate or empty name: {where}"
            names.add(c["name"])
            assert len(c["definition"]) >= 30, f"definition too short: {where}"
            assert 3 <= len(c["points"]) <= 5, f"need 3-5 points: {where}"
            assert all(len(p) >= 20 for p in c["points"]), f"point too short: {where}"
            assert len(f"{category} · {group} · {c['name']} — Troubleshooting") <= 120, f"title too long: {where}"
            total += 1
    return total
