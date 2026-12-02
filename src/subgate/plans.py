"""Subscription plans, loaded from a TOML file."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Plan:
    id: str
    name: str
    days: int
    stars: int  # Telegram Stars (XTR); Telegram requires Stars for digital goods
    usd_cents: int  # Stripe price in US cents

    def __post_init__(self) -> None:
        if not self.id or not self.id.replace("_", "").isalnum():
            raise ValueError(f"plan id must be alphanumeric/underscore: {self.id!r}")
        if self.days <= 0:
            raise ValueError(f"plan {self.id}: days must be > 0")
        if self.stars <= 0 or self.usd_cents <= 0:
            raise ValueError(f"plan {self.id}: prices must be > 0")


class PlanCatalog:
    def __init__(self, plans: list[Plan]) -> None:
        if not plans:
            raise ValueError("at least one plan is required")
        self._plans = {p.id: p for p in plans}
        if len(self._plans) != len(plans):
            raise ValueError("duplicate plan ids")

    @classmethod
    def from_file(cls, path: str | Path) -> PlanCatalog:
        with open(path, "rb") as f:
            data = tomllib.load(f)
        return cls([Plan(**raw) for raw in data.get("plans", [])])

    def get(self, plan_id: str) -> Plan | None:
        return self._plans.get(plan_id)

    def __iter__(self):
        return iter(self._plans.values())
