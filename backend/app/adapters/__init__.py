"""External integration adapters.

M2 ships one implementation: the local asynchronous simulator. The abstract
interface in :mod:`app.adapters.base` is the seam a real voice-engine
integration implements later without touching services or routes.

The provider *boundary* for a future HTTP engine lives in
:mod:`app.adapters.dograh_boundary`. It is deliberately inert in M2: it defines
the fixed endpoints and the response normalisation, and performs no network I/O.
"""

from app.adapters.base import (
    CallEngineAdapter,
    CallSessionResult,
    DialState,
    EngineError,
    EngineRejected,
    EngineRunSnapshot,
    EngineTurn,
    EngineUnavailable,
    ExtractedAnswer,
    InitiateCallRequest,
    InitiationResult,
)
from app.adapters.mock_dograh import (
    SIMULATED_NOTICE,
    SIMULATION_BANNER,
    MockDograhAdapter,
    get_call_adapter,
)

__all__ = [
    "CallEngineAdapter",
    "CallSessionResult",
    "DialState",
    "EngineError",
    "EngineRejected",
    "EngineRunSnapshot",
    "EngineTurn",
    "EngineUnavailable",
    "ExtractedAnswer",
    "InitiateCallRequest",
    "InitiationResult",
    "MockDograhAdapter",
    "SIMULATED_NOTICE",
    "SIMULATION_BANNER",
    "get_call_adapter",
]
