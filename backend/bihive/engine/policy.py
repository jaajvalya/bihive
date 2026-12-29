"""Effective data access for one person: row rules and masked fields.

Rules that apply to the same person are combined with AND. A rule that needs an attribute the
person does not have matches no rows, so a missing attribute never opens data.
"""

import hashlib
import json
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AccessPolicy, Field, GroupMember, UserAccount

MASKED_SENSITIVITIES = ("personal", "restricted")


@dataclass(frozen=True)
class RowRule:
    policy_name: str
    dataset_ids: frozenset[str]
    term: str
    op: str
    value: tuple


@dataclass
class EffectivePolicy:
    rules: list[RowRule] = field(default_factory=list)
    masked: set[str] = field(default_factory=set)

    def rules_for(self, dataset_id: str) -> list[RowRule]:
        return [r for r in self.rules if dataset_id in r.dataset_ids]

    @property
    def signature(self) -> str:
        parts = [
            sorted([sorted(r.dataset_ids), r.term, r.op, sorted(map(str, r.value))] for r in self.rules),
            sorted(self.masked),
        ]
        return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def effective_policy(db: Session, user: UserAccount) -> EffectivePolicy:
    groups = set(db.scalars(select(GroupMember.group_id).where(GroupMember.user_id == user.id)))
    result = EffectivePolicy()
    result.masked = set(db.scalars(select(Field.id).where(Field.sensitivity.in_(MASKED_SENSITIVITIES))))
    explicit_masks: set[str] = set()
    unmasked: set[str] = set()
    for policy in db.scalars(select(AccessPolicy).where(AccessPolicy.enabled.is_(True))):
        applies = (
            policy.subject_type == "everyone"
            or (policy.subject_type == "user" and policy.subject_id == user.id)
            or (policy.subject_type == "group" and policy.subject_id in groups)
        )
        if not applies:
            continue
        if policy.kind == "mask":
            explicit_masks.update(policy.field_ids)
        elif policy.kind == "unmask":
            unmasked.update(policy.field_ids)
        elif policy.condition:
            condition = policy.condition
            if condition.get("attribute"):
                value = (user.attributes or {}).get(condition["attribute"])
            else:
                value = condition.get("value")
            values = value if isinstance(value, list) else [] if value in (None, "") else [value]
            result.rules.append(
                RowRule(
                    policy.name,
                    frozenset(policy.dataset_ids),
                    condition["term"],
                    condition.get("op", "in"),
                    tuple(values),
                )
            )
    result.masked = (result.masked - unmasked) | explicit_masks
    return result
