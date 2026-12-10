"""External integration adapters.

In M1 only the local simulation adapter exists. The abstract interface is the
seam a real voice-engine integration will implement later, without any change
to the service or API layers.
"""

from app.adapters.base import (
    CallEngineAdapter,
    CallSessionResult,
    EngineTurn,
    ExtractedAnswer,
)
from app.adapters.mock_dograh import MockDograhAdapter, get_call_adapter

__all__ = [
    "CallEngineAdapter",
    "CallSessionResult",
    "EngineTurn",
    "ExtractedAnswer",
    "MockDograhAdapter",
    "get_call_adapter",
]
