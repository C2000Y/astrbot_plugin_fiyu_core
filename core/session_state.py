"""Per-message, in-flight turn and per-scope state owned by Engine."""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field

from .decision import DecisionTraffic
from .diagnostics import TurnTrace
from .vision import VisionTurn
from .web import WebTurn


@dataclass
class Pending:
    event: object
    row: dict
    info: dict
    persona: dict
    denied: str = ""
    scene: str = ""
    detail: str = ""
    replan_depth: int = 0
    replan_parent: int = 0
    cooldown: list[str] = field(default_factory=list)
    vision: VisionTurn = field(default_factory=VisionTurn)
    trace: TurnTrace | None = None


@dataclass
class TurnControl:
    uid: str
    seq: int
    replan_depth: int = 0
    action: str = ""
    event: asyncio.Event = field(default_factory=asyncio.Event)
    web_turn: WebTurn | None = None


@dataclass
class SessionState:
    pending: deque = field(default_factory=deque)
    images: deque = field(default_factory=lambda: deque(maxlen=50))
    media: deque = field(default_factory=lambda: deque(maxlen=12))
    web_links: deque = field(default_factory=lambda: deque(maxlen=40))
    worker: asyncio.Task | None = None
    last_arrival: float = 0
    last_reply: float = 0
    last_target: str = ""
    attention_until: float = 0
    attention_calls: int = 0
    attention_replies: int = 0
    attention_input: int = 0
    attention_output: int = 0
    replies: deque = field(default_factory=deque)
    unsolicited: deque = field(default_factory=deque)
    last_text: str = ""
    last_seen: float = 0
    energy: float = 0.65
    energy_at: float = 0
    turn: TurnControl | None = None
    last_vision_observation: float | None = None
    traffic: DecisionTraffic = field(default_factory=DecisionTraffic)
    media_clarifications: dict = field(default_factory=dict)
    media_cancelled_before: dict = field(default_factory=dict)
    last_ordinary_reply: float | None = None
