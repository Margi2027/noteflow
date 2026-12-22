"""Concept content for seed_concept_notes: {category: {group: [concept, ...]}}."""

from . import aws, databases, docker, git_cicd, kubernetes, linux, monitoring, networking, terraform
from ._base import validate

CONCEPTS = {}
for _module in (kubernetes, docker, linux, git_cicd, terraform, aws, networking, databases, monitoring):
    validate(_module.CATEGORY, _module.GROUPS)
    CONCEPTS[_module.CATEGORY] = _module.GROUPS
