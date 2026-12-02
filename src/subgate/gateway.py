"""What the core needs from each chat platform."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol


class AccessGateway(Protocol):
    platform: str

    async def grant(self, external_id: str, expires_at: datetime) -> None:
        """Give the user access (role / invite link) and tell them until when."""

    async def revoke(self, external_id: str) -> None:
        """Remove the user's access."""

    async def notify(self, external_id: str, text: str) -> None:
        """Send the user a direct message. Must not raise if the user can't be reached."""
