"""Instance-local fixed UTC offset and durable, non-duplicating daily cutover.

Existing ledgers use date keys rather than individual timestamps. Never
rebucket them. On a change, keep the current day until BOTH clocks have left
that day. The affected transition day may be longer/shorter than usual.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone, date, time as daytime
from functools import wraps
import re
import threading
import time

DEFAULT_OFFSET = 480
_clock = ContextVar("fiyu_clock", default=None)


def parse_offset(value):
    if not isinstance(value, str):
        raise ValueError("GMT 时区需填写 +8、0、-5 或 +05:30")
    m = re.fullmatch(r"(?:GMT)?([+-]?)(\d{1,2})(?::(\d{2}))?", value.strip(), re.I)
    if not m or (not m[1] and (int(m[2]) or int(m[3] or 0))) or int(m[3] or 0) > 59:
        raise ValueError("GMT 时区格式无效（如 +8、0、-5、+05:30）")
    minutes = (int(m[2])*60 + int(m[3] or 0)) * (-1 if m[1] == "-" else 1)
    if not -720 <= minutes <= 840:
        raise ValueError("GMT 时区范围 -12:00～+14:00")
    return minutes


def offset_label(minutes):
    hours, remainder = divmod(abs(minutes), 60)
    return f"GMT{'+' if minutes >= 0 else '-'}{hours:02d}:{remainder:02d}"


def tz(minutes):
    return timezone(timedelta(minutes=minutes), offset_label(minutes))


def _local_day(at, offset):
    return datetime.fromtimestamp(at, tz(offset)).date()


def _midnight(day, offset):
    return datetime.combine(day, daytime.min, tz(offset)).timestamp()


class Clock:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self.epochs = []
        if path.is_file():
            from .util import read_json
            raw = read_json(path)
            if not isinstance(raw, dict) or not isinstance(raw.get("epochs"), list):
                raise ValueError("时区迁移状态无效")
            last = 0
            for row in raw["epochs"]:
                if (not isinstance(row, dict) or type(row.get("at")) not in (int,float)
                        or type(row.get("from")) not in (int,float)
                        or not last <= row["from"] <= row["at"]
                        or type(row.get("offset")) is not int or not -720 <= row["offset"] <= 840):
                    raise ValueError("时区迁移状态无效")
                date.fromisoformat(row["hold_day"])
                self.epochs.append(dict(row))
                last = row["at"]

    def _offset(self, at):
        offset = DEFAULT_OFFSET
        for row in self.epochs:
            if at < row["at"]:
                break
            offset = row["offset"]
        return offset

    def offset(self, at=None):
        with self.lock:
            return self._offset(time.time() if at is None else at)

    def day(self, at=None):
        at = time.time() if at is None else at
        with self.lock:
            offset = DEFAULT_OFFSET
            for row in self.epochs:
                if at < row["from"]:
                    break
                if at < row["at"]:
                    # Keep the original date during the transition; do not grant
                    # a second daily allowance while one clock is still on D.
                    return row["hold_day"]
                offset = row["offset"]
            return _local_day(at, offset).isoformat()

    def set_target(self, target, at=None):
        from .util import atomic_json
        at = time.time() if at is None else at
        with self.lock:
            old = self._offset(at)
            pending = self.epochs[-1] if self.epochs and self.epochs[-1]["at"] > at else None
            if (pending and pending["offset"] == target) or (not pending and old == target):
                return
            held = date.fromisoformat(self.day(at))
            completed = self.epochs[:-1] if pending else self.epochs[:]
            # Preserve an already-held period if the administrator changes
            # their choice before the pending transition completes.
            start = pending["from"] if pending else at
            following = held + timedelta(days=1)
            cutover = max(_midnight(following, old), _midnight(following, target), at)
            completed.append({"from":start,"at":cutover,"offset":target,"hold_day":held.isoformat()})
            atomic_json(self.path, {"epochs":completed})
            self.epochs = completed

    def status(self, at=None):
        at = time.time() if at is None else at
        with self.lock:
            current = self._offset(at)
            info = {"offset_minutes":current, "label":offset_label(current), "day":self.day(at),
                    "history_note":"历史日期保留原统计日界，未重新分桶。",
                    "changed":bool(self.epochs)}
            if self.epochs and self.epochs[-1]["at"] > at:
                row = self.epochs[-1]
                info.update(target=offset_label(row["offset"]), switch_at=row["at"])
            return info


@contextmanager
def clock_scope(clock):
    token = _clock.set(clock)
    try:
        yield
    finally:
        _clock.reset(token)


def current_clock():
    return _clock.get()


def app_timezone(at=None):
    clock = _clock.get()
    return tz(clock.offset(at) if clock else DEFAULT_OFFSET)


def clock_day(at=None):
    clock = _clock.get()
    if clock:
        return clock.day(at)
    return _local_day(time.time() if at is None else at, DEFAULT_OFFSET).isoformat()


def engine_clock(fn):
    @wraps(fn)
    async def wrapped(self, *args, **kwargs):
        with clock_scope(self.config.clock):
            return await fn(self, *args, **kwargs)
    return wrapped
