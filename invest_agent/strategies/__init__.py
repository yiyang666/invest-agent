"""Deterministic, versioned strategy calculations with no execution access."""

from .dca import (
    InstrumentRoute,
    build_monthly_allocation,
    generate_simulated_subscriptions,
)

__all__ = [
    "InstrumentRoute",
    "build_monthly_allocation",
    "generate_simulated_subscriptions",
]
