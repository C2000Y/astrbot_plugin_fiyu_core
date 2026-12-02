"""Resolve a selected provider without copying credentials into Fiyu configuration.

Only documented official origins are accepted. Never forward a configured key to
an independently supplied host; env fallback is a separate, explicit route.
"""
from __future__ import annotations

import os
import asyncio
from dataclasses import dataclass, field

import aiohttp

from .media_policy import DASHSCOPE_MODEL_TYPES, media_target, valid_origin
from .telemetry import ModelFailure


@dataclass(frozen=True)
class NativeMediaProvider:
    provider: str
    model: str
    origin: str
    api_key: str = field(repr=False)
    source: str = "astrbot"


class MediaCredentials:
    def __init__(self, host, config):
        self.host, self.config = host, config

    def catalog(self):
        try:
            items = self.host.media_provider_catalog()
            return [p for p in items if isinstance(p, dict) and p.get("id") and p.get("model")]
        except Exception:
            return []

    def direct(self, kind, provider, cfg=None):
        if kind in ("image", "omni"):
            return True
        if cfg is not None:
            backend = cfg["media"][kind].get("backend", "auto")
            if backend != "auto":
                return backend == "native"
        if kind != "stt":
            return False
        return provider in DASHSCOPE_MODEL_TYPES["stt"] or any(
            p["id"] == provider and p["model"] in DASHSCOPE_MODEL_TYPES["stt"]
            for p in self.catalog()
        )

    def resolve(self, kind, provider, cfg=None):
        cfg = (cfg or self.config.snapshot())["media"]
        entries = self.catalog()
        models = DASHSCOPE_MODEL_TYPES.get(kind, ())
        chosen = next((p for p in entries if p["id"] == provider), None)
        explicit = cfg["tts"].get("native_provider") if kind == "tts" else ""
        if explicit:
            # Use the account explicitly selected by the operator, even if
            # that chat Provider's own model is not a speech model.
            model = provider
            chosen = next((p for p in entries if p["id"] == explicit), None)
            if not chosen:
                raise ModelFailure("provider_unavailable")
            if model not in models:
                raise ModelFailure("unsupported_modality")
        elif chosen:
            if chosen["model"] not in models:
                raise ModelFailure("unsupported_modality")
            model = chosen["model"]
        elif provider in models:
            model = provider
            # A pre-v0.3.1 raw name auto-migrates to a unique matching Provider.
            candidates = [p for p in entries if p["model"] == model and valid_origin(p.get("origin"))]
            credential_id = cfg["credential_provider"]
            if len(candidates) == 1:
                chosen = candidates[0]
            elif credential_id:
                chosen = next((p for p in entries if p["id"] == credential_id), None)
                if not chosen:
                    raise ModelFailure("provider_unavailable")
            elif len(candidates) > 1:
                raise ModelFailure("provider_ambiguous")
            elif any(p["model"] == model for p in entries):
                # An explicitly registered model has the wrong protocol/origin.
                # Don't silently send its key elsewhere or charge another account.
                raise ModelFailure("provider_endpoint_invalid")
        else:
            raise ModelFailure("provider_unavailable")
        if chosen:
            origin = chosen.get("origin")
            if not valid_origin(origin):
                raise ModelFailure("provider_endpoint_invalid")
            try:
                key = self.host.media_provider_key(chosen["id"])
            except Exception:
                raise ModelFailure("credential_missing") from None
            if not isinstance(key, str) or not key.strip():
                raise ModelFailure("credential_missing")
            return NativeMediaProvider(chosen["id"], model, origin, key.strip())
        origin = cfg["api_origin"]
        if not valid_origin(origin):
            raise ModelFailure("provider_endpoint_invalid")
        key = os.environ.get("FIYU_DASHSCOPE_API_KEY") or os.environ.get("DASHSCOPE_API_KEY")
        if not key or not key.strip():
            raise ModelFailure("credential_missing")
        return NativeMediaProvider(provider, model, origin, key.strip(), "environment")

    def describe(self, kind, cfg):
        """Administrator-only, secret-free, no paid request."""
        settings = cfg["media"][kind]
        provider = media_target(kind, settings)
        direct = self.direct(kind, provider, cfg)
        info = {"kind": kind, "enabled": settings["enabled"], "provider": provider,
                "backend": "native" if direct else "astrbot", "selection": provider}
        if not settings["enabled"]:
            return {**info, "status": "disabled"}
        try:
            if not provider:
                raise ModelFailure("provider_unavailable")
            if direct:
                bound = self.resolve(kind, provider, cfg)
                return {**info, "status": "ready", "source": bound.source,
                        "provider": bound.provider, "model": bound.model, "origin": bound.origin}
            if hasattr(self.host, "has_media_provider") and not self.host.has_media_provider(kind, provider):
                raise ModelFailure("provider_unavailable")
            return {**info, "status": "ready", "source": "astrbot", "model": provider}
        except ModelFailure as exc:
            return {**info, "status": "unavailable", "reason": exc.category, "message": str(exc)}

    async def probe(self, kind, cfg):
        """Non-generating connectivity/auth probe; never submits a media job."""
        status = self.describe(kind, cfg)
        if status["status"] != "ready" or status["backend"] != "native":
            return {**status, "probe": "not_applicable"}
        try:
            bound = self.resolve(kind, media_target(kind, cfg["media"][kind]), cfg)
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10), trust_env=True) as session:
                async with session.get(bound.origin + "/compatible-mode/v1/models",
                    headers={"Authorization": "Bearer " + bound.api_key}, allow_redirects=False) as response:
                    code = response.status
                    return {**status, "probe": "reachable" if 200 <= code < 300 else
                            "auth_error" if code in (401, 403) else "http_error",
                            "http_status": code}
        except asyncio.TimeoutError:
            return {**status, "probe": "timeout"}
        except aiohttp.ClientError:
            return {**status, "probe": "connection_error"}
        except ModelFailure as exc:
            return {**status, "status":"unavailable", "reason":exc.category, "message":str(exc), "probe":"not_applicable"}
