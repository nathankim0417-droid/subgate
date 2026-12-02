from datetime import datetime

import pytest

from subgate.db import make_session_factory
from subgate.plans import Plan, PlanCatalog
from subgate.service import SubscriptionService

NOW = datetime(2026, 1, 1, 12, 0, 0)


@pytest.fixture
def catalog() -> PlanCatalog:
    return PlanCatalog(
        [
            Plan(id="monthly", name="Monthly", days=30, stars=250, usd_cents=500),
            Plan(id="quarterly", name="Quarterly", days=90, stars=650, usd_cents=1300),
        ]
    )


@pytest.fixture
def service(catalog) -> SubscriptionService:
    return SubscriptionService(make_session_factory("sqlite://"), catalog)
