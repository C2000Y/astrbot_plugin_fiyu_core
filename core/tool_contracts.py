"""Contracts shared by the conversational tool loop and deferred executors."""
from dataclasses import dataclass


@dataclass(frozen=True)
class DeferredAction:
    """A validated plan, not proof that an operation has run.

    The registered executor checks live access, reserves costs and performs the
    operation outside the model's function-call loop.
    """
    name: str
    args: dict
