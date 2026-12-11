"""Route modules.

Only modules that exist are imported here; each is mounted in ``app.main``.
"""

from app.api.routes import (
    applications,
    calls,
    candidates,
    dashboard,
    health,
    jobs,
    provider_status,
    telephony,
    webhooks,
)

__all__ = [
    "applications",
    "calls",
    "candidates",
    "dashboard",
    "health",
    "jobs",
    "provider_status",
    "telephony",
    "webhooks",
]
