import pytest


@pytest.fixture(autouse=True)
def reset_rate_limits():
    """Each test starts with fresh sign-up / login counters (they're in memory in the real app)."""
    from app import auth
    auth.signups.events.clear()
    auth.login_failures.events.clear()
    yield
