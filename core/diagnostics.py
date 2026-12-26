"""Correlation for a chat turn and bounded projections of public web data."""

from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
import re
from urllib.parse import unquote, urlsplit

from .credential_protection import redact
from .util import clean
from .web_content import URL, public_url


@dataclass
class TurnTrace:
    message: int
    public_group: bool
    calls: int = 0
    web_secrets: set[str] = field(default_factory=set, repr=False)


turn_trace = ContextVar("fiyu_turn_trace", default=None)
call_trace = ContextVar("fiyu_call_trace", default=(0, 0))


def emit_ingress(log, module: str, code: str, *args, **fields) -> None:
    """A broken log sink cannot undo a committed receipt or interrupt queue mutation."""
    with suppress(Exception):
        log.emit(module, code, *args, **fields)


@contextmanager
def trace_turn(trace):
    turn = turn_trace.set(trace)
    call = call_trace.set((0, 0))
    try:
        yield
    finally:
        call_trace.reset(call)
        turn_trace.reset(turn)


def traced_call(method):
    @wraps(method)
    async def run(*args, **kwargs):
        trace = turn_trace.get()
        if trace is None:
            return await method(*args, **kwargs)
        trace.calls += 1
        token = call_trace.set((trace.calls, call_trace.get()[0]))
        try:
            return await method(*args, **kwargs)
        finally:
            call_trace.reset(token)
    return run


_LABELED_SECRET = re.compile(
    r"(?i)\b(?:authorization|(?:x[-_ ])?api[-_ ]?key|(?:access[-_ ]?|refresh[-_ ]?)token|"
    r"cookie|set-cookie|session(?:id)?|client[-_ ]?secret|signature|credential|password)"
    r"[\"']?\s*[:=]\s*(?:bearer\s+)?(?:\"[^\"\n]*\"|'[^'\n]*'|[^\s,，；;]+)"
)
_OPAQUE_VALUE = re.compile(r"(?<![\w-])[A-Za-z0-9_~+/=-]{24,}(?![\w-])")


def _remove_web_secrets(value):
    trace = turn_trace.get()
    if trace:
        for secret in sorted(trace.web_secrets, key=len, reverse=True):
            value = value.replace(secret, "[已隐藏]")
    return value


def public_text(value, limit, secrets=()):
    if not isinstance(value, str):
        return ""
    sample = _remove_web_secrets(unquote(_remove_web_secrets(value[:8192])))
    sample = _LABELED_SECRET.sub("[已隐藏]", redact(sample, secrets))
    sample = URL.sub("[链接]", sample)
    sample = _OPAQUE_VALUE.sub("[已隐藏]", sample)
    return " ".join(clean(sample, limit).split())


def public_source(value, secrets=()):
    url = public_url(value)
    if not url:
        return ""
    # Diagnostics need the page identity, never its query parameters or fragment.
    decoded = unquote(url)
    if _remove_web_secrets(decoded) != decoded or redact(decoded, secrets) != decoded:
        return ""
    path = unquote(urlsplit(url).path)
    if (_LABELED_SECRET.search(path) or _OPAQUE_VALUE.search(path.split("/")[-1])
            or any(_OPAQUE_VALUE.fullmatch(segment) for segment in path.split("/"))
            or re.search(r"(?i)/(?:token|secret|session|key|credential|signed)/", path)):
        return ""
    return url.split("?", 1)[0][:320]


def public_results(rows, secrets=()):
    if not isinstance(rows, list):
        return []
    return [
        {"rank": rank, "url": public_source(row.get("url"), secrets),
         "title": public_text(row.get("title"), 100, secrets), "snippet": public_text(row.get("snippet"), 180, secrets),
         "published_at": public_text(row.get("published_at"), 40, secrets)}
        for rank, row in enumerate(rows[:6], start=1) if isinstance(row, dict)
    ]


def public_evidence(value, secrets=()):
    if not isinstance(value, dict):
        return {}
    result = {}
    if value.get("status") in ("ok", "partial", "unavailable"):
        result["status"] = value["status"]
    elif value.get("error"):
        result["status"] = "unavailable"
    if rows := public_results(value.get("results"), secrets):
        result["results"] = rows
    page = value.get("page")
    if isinstance(page, dict):
        excerpt = {"url": public_source(page.get("url"), secrets)}
        for key, limit in (("title", 100), ("published_at", 40), ("body", 320),
                           ("pinned_comment", 180), ("comment_excerpt", 180)):
            item = page.get(key)
            if isinstance(item, dict):
                item = item.get("text")
            if text := public_text(item, limit, secrets):
                excerpt[key] = text
        if isinstance(page.get("comments"), list):
            excerpt["comments"] = [public_text(row.get("text"), 120, secrets)
                                   for row in page["comments"][:3] if isinstance(row, dict)]
        result["page"] = excerpt
    if source := public_source(value.get("source_url"), secrets):
        result["source_url"] = source
    if isinstance(value.get("links"), list):
        result["links"] = [url for link in value["links"][:6] if (url := public_source(link, secrets))]
    if text := public_text(value.get("legacy_text"), 320, secrets):
        result["legacy_text"] = text
    visual = value.get("visual_evidence", value)
    if isinstance(visual, dict) and isinstance(visual.get("observations"), list):
        result["observations"] = [
            {"id": item["id"], "description": public_text(item.get("description"), 180, secrets)}
            for item in visual["observations"][:4]
            if isinstance(item, dict) and isinstance(item.get("id"), str)
            and re.fullmatch(r"webimg-[a-f0-9]{16}", item["id"])
        ]
    if isinstance(value.get("missing_fields"), list):
        result["missing_fields"] = [field for field in value["missing_fields"][:12]
                                     if isinstance(field, str) and re.fullmatch(r"[a-z_/]{1,48}", field)]
    return result
