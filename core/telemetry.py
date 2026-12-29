from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from collections import defaultdict, deque
from datetime import date, timedelta
from pathlib import Path

from aiohttp import ClientConnectionError

from .budget import (POOL_FIELDS, POOL_LABELS, REPLY_MODULES, budget_pool,
                     budget_snapshot, pool_used)
from .diagnostics import (call_trace, public_evidence, public_results, public_source,
                          public_text, traced_call, turn_trace)
from .embedding import EmbeddingProtocolError, EmbeddingResult, batches, embedding_profile, validated_vectors
from .credential_protection import redact
from .util import MAX_REPLY_CHARS, clean, conservative_tokens, day_key, dump, stamp


class BalanceCheckError(ValueError):
    """Only these public diagnostics may appear in the dashboard or log."""
    REASONS = {
        "provider": "找不到支持余额查询的 Provider",
        "endpoint": "Provider 的 API Base 与官方 DeepSeek 接口不匹配",
        "key": "所选 Provider 缺少可用密钥",
        "http": "余额接口返回 HTTP 错误",
        "payload": "余额响应格式或数值无效",
        "currency": "响应中缺少所选币种",
    }

    def __init__(self, code, http_status=None):
        reason = self.REASONS[code]
        if code == "http" and type(http_status) is int:
            reason += f"（{http_status}）"
        super().__init__(reason)


_MODEL_ERROR_REASONS = {
    "provider_unavailable": "模型服务当前不可用",
    "credential_missing": "未获取到所选媒体 Provider 的 API Key",
    "provider_endpoint_invalid": "媒体 Provider 的接口地址不属于受支持的官方服务",
    "provider_request_invalid": "媒体接口拒绝了请求参数",
    "provider_ambiguous": "存在多个同模型 Provider，需要明确选择",
    "media_permission_denied": "当前会话没有此媒体能力的授权",
    "media_input_missing": "没有可用的媒体输入或绘图内容",
    "media_source_unavailable": "媒体附件没有可读取的本地文件或受支持的 QQ CDN 地址",
    "media_download_failed": "媒体附件下载失败或已过期",
    "media_size_limit": "媒体文件超过已设置的接收或提交大小上限",
    "media_duration_limit": "媒体时长超过已设置的单次上限",
    "media_converter_missing": "宿主缺少音视频转换或探测组件",
    "media_conversion_failed": "音视频读取或转码失败，未获得完整可用结果",
    "image_input_missing": "没有当前请求者可用于编辑的近期图片",
    "submission_unknown": "媒体结果的发送状态无法确认",
    "media_result_unknown": "供应商可能已受理，但未取得可确认的生成结果",
    "media_generation_failed": "供应商确认媒体任务未生成成功",
    "credential_invalid": "媒体接口拒绝了密钥鉴权",
    "media_job_busy": "媒体任务正在处理，请稍后再试",
    "timeout": "模型服务响应超时",
    "rate_limit": "模型服务限制了调用频率",
    "quota_exhausted": "模型服务额度不足",
    "content_rejected": "模型服务拒绝处理这条请求",
    "unsupported_modality": "模型服务不支持该媒体类型",
    "invalid_response": "模型返回的格式无效",
    "unknown": "没有可识别的模型故障详情",
}

# Keep only documented machine-readable values. Messages and raw completion data
# may contain private prompts, URL query strings or credentials.
_PROVIDER_ERROR_KINDS = {
    "DataInspectionFailed": "content_rejected",
    "data_inspection_failed": "content_rejected",
    "content_policy_violation": "content_rejected",
    "content_filter": "content_rejected",
    "image_content_policy_violation": "content_rejected",
    "unsupported_image_media_type": "unsupported_modality",
    "insufficient_quota": "quota_exhausted",
    "Throttling.AllocationQuota": "quota_exhausted",
    "Arrearage": "quota_exhausted",
    "isv.OUT_OF_SERVICE": "quota_exhausted",
    "Throttling.RateQuota": "rate_limit",
    "rate_limit_exceeded": "rate_limit",
    "InvalidApiKey": "provider_unavailable",
    "invalid_api_key": "provider_unavailable",
    "AccessDenied": "provider_unavailable",
    "access_denied": "provider_unavailable",
    "ModelNotFound": "provider_unavailable",
    "model_not_found": "provider_unavailable",
    "ServiceUnavailable": "provider_unavailable",
}


def _http_error_status(value):
    return value if type(value) is int and 400 <= value <= 599 else None


def _provider_error_code(value):
    return value if type(value) is str and value in _PROVIDER_ERROR_KINDS else None


class ModelFailure(RuntimeError):
    """A model failure with only safe fields for the plugin log and dashboard."""

    def __init__(self, category, *, http_status=None, provider_code=None):
        self.category = (
            category if type(category) is str and category in _MODEL_ERROR_REASONS else "unknown"
        )
        self.http_status = _http_error_status(http_status)
        self.provider_code = _provider_error_code(provider_code)
        super().__init__(_MODEL_ERROR_REASONS[self.category])

    def log_fields(self):
        fields = {"error_kind": self.category}
        if self.http_status is not None:
            fields["http_status"] = self.http_status
        if self.provider_code is not None:
            fields["provider_code"] = self.provider_code
        return fields


def _model_failure(source):
    if isinstance(source, ModelFailure):
        return source
    # OpenAI-compatible SDKs expose the code directly or as body.error.code.
    body = getattr(source, "body", None) if isinstance(source, Exception) else None
    error = body.get("error") if isinstance(body, dict) else None
    samples = (
        getattr(source, "error_code", None),
        getattr(source, "code", None),
        error.get("code") if isinstance(error, dict) else None,
        body.get("code") if isinstance(body, dict) else None,
    )
    code = next((code for value in samples if (code := _provider_error_code(value))), None)
    statuses = (
        getattr(source, "status_code", None),
        getattr(source, "status", None),
        getattr(getattr(source, "response", None), "status_code", None),
    )
    status = next((status for v in statuses if (status := _http_error_status(v))), None)
    if code:
        kind = _PROVIDER_ERROR_KINDS[code]
    elif isinstance(source, (TimeoutError, asyncio.TimeoutError)) or status in (408, 504):
        kind = "timeout"
    elif status == 429:
        kind = "rate_limit"
    elif status == 402:
        kind = "quota_exhausted"
    elif (
        isinstance(source, (ConnectionError, ClientConnectionError))
        or status in (401, 403, 404)
        or (status is not None and status >= 500)
    ):
        kind = "provider_unavailable"
    else:
        kind = "unknown"
    return ModelFailure(kind, http_status=status, provider_code=code)


class DailyLog:
    PATTERN = re.compile(r"^fiyu-(\d{4}-\d{2}-\d{2})(?:-(\d+))?\.jsonl$")

    def __init__(self, path: Path, config, logger: logging.Logger):
        self.path, self.config, self.logger = path, config, logger
        self.path.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.recent = deque(maxlen=500)

    def emit(
        self, module: str, code: str, level="INFO", *, scope="", reason="", **metrics
    ):
        self._emit(module, code, level, scope, reason, metrics)

    def public_web(self, code, *, scope, query=None, url=None, rows=None, evidence=None, **metrics):
        trace = turn_trace.get()
        if not trace or not trace.public_group or not self.config.snapshot()["logs"]["public_web_details"]:
            return
        try:
            secrets = getattr(self.config, "credential_values", tuple)()
        except (ValueError, OSError):
            self.logger.warning("[Fiyu Core] 凭据保护索引不可用，已阻止写入诊断内容")
            return
        details = {}
        if query is not None:
            details["query"] = public_text(query, 240, secrets)
        if url is not None:
            details["url"] = public_source(url, secrets)
        if rows is not None:
            details["results"] = public_results(rows, secrets)
        if evidence is not None:
            details["evidence"] = public_evidence(evidence, secrets)
        self._emit("WEB", code, "INFO", scope, "", metrics, details)

    def _emit(self, module, code, level, scope, reason, metrics, public_details=None):
        # Only the public-web projection can include text from queries or evidence.
        cfg = self.config.snapshot()["logs"]
        if getattr(logging, level, logging.INFO) < getattr(
            logging, cfg["level"], logging.INFO
        ):
            return
        try:
            secrets = getattr(self.config, "credential_values", tuple)()
        except (ValueError, OSError):
            self.logger.warning("[Fiyu Core] 凭据保护索引不可用，已阻止写入日志内容")
            return

        def safe_text(text, limit):
            return clean(redact(str(text or ""), secrets), limit)

        entry = {
            "time": stamp(),
            "level": level,
            "module": safe_text(module, 35),
            "code": safe_text(code, 70),
        }
        if scope:
            entry["scope"] = str(scope)[:12]
        if reason:
            entry["reason"] = safe_text(reason, 160)
        if trace := turn_trace.get():
            message = metrics.pop("turn_id", None)
            entry["turn_id"] = trace.message
            if type(message) is int and message != trace.message:
                metrics.setdefault("message_seq", message)
            call, parent = call_trace.get()
            if call:
                entry["call_id"] = call
            if parent:
                entry["parent_call_id"] = parent
        for k, v in metrics.items():
            if k == "error_kind":
                if type(v) is str and v in _MODEL_ERROR_REASONS:
                    entry[k] = v
            elif k == "provider_code":
                if code := _provider_error_code(v):
                    entry[k] = code
            elif k == "http_status":
                if status := _http_error_status(v):
                    entry[k] = status
            elif k == "stage":
                if v in ("observe", "pre-decision", "reply", "prepare", "reserve", "acknowledge",
                         "submit", "poll", "download", "deliver", "credentials", "summary", "ingress",
                         "probe", "convert", "tool", "synthesize", "normalize", "profile"):
                    entry[k] = v
            elif type(v) in (float, int, bool) or v is None:
                entry[k] = v
            elif module == "REPLY" and k == "part_chars" and isinstance(v, list):
                entry[k] = [n for n in v[:8] if type(n) is int and 0 <= n <= MAX_REPLY_CHARS]
            elif k == "message_seqs" and isinstance(v, list):
                entry[k] = [n for n in v[:40] if type(n) is int and n > 0]
            elif k == "asset_ids" and isinstance(v, (list, tuple)):
                entry[k] = [str(x)[:40] for x in v[:16] if isinstance(x, str) and re.fullmatch(r"[a-z]{3}-\d+-\d+|#\d+", x)]
            elif k == "budget_pool":
                if type(v) is str and v in POOL_FIELDS:
                    entry[k] = v
            elif module == "MEDIA" and k == "components" and isinstance(v, list):
                entry[k] = [c for c in v[:24] if c in (
                    "At", "AtAll", "Plain", "Record", "Video", "Image", "File", "Reply", "Poke", "Attachment")]
            elif k in ("provider", "tool", "exception", "task", "status", "job", "source", "outcome",
                       "backend", "media_type", "platform", "session_kind", "container", "codec",
                       "association", "link_state", "mode", "groups", "mention_target", "intent", "unit",
                       "tier", "query_signal"):
                entry[k] = safe_text(v, 120)
        if public_details:
            entry.update(public_details)
        entry = redact(entry, secrets)
        with self.lock:
            self.recent.append(entry)
            try:
                limit = cfg["max_file_mb"] * 1024 * 1024
                name = f"fiyu-{day_key()}"
                p = self.path / f"{name}.jsonl"
                idx = 0
                while p.exists() and p.stat().st_size >= limit:
                    idx += 1
                    p = self.path / f"{name}-{idx}.jsonl"
                with p.open("a", encoding="utf-8") as f:
                    f.write(dump(entry) + "\n")
            except OSError:
                self.logger.warning("[Fiyu Core] 独立日志写入失败（请检查磁盘）")
        if level in ("WARNING", "ERROR"):
            self.logger.log(
                getattr(logging, level),
                "[Fiyu Core][%s] %s %s",
                entry["module"],
                entry["code"],
                entry.get("exception", entry.get("reason", "")),
            )

    def clean_old(self, retention: int, today: str | None = None) -> int:
        cutoff = date.fromisoformat(today or day_key()) - timedelta(days=retention - 1)
        n = 0
        with self.lock:
            for path in self.path.iterdir():
                m = self.PATTERN.fullmatch(path.name)
                if not m or not path.is_file() or path.is_symlink():
                    continue
                try:
                    if date.fromisoformat(m.group(1)) < cutoff:
                        path.unlink()
                        n += 1
                except (OSError, ValueError):
                    continue
        return n

    def days(self) -> list[str]:
        with self.lock:
            return sorted(
                {
                    m.group(1)
                    for p in self.path.iterdir()
                    if (m := self.PATTERN.fullmatch(p.name))
                    and p.is_file()
                    and not p.is_symlink()
                },
                reverse=True,
            )

    def list(self, day="", level="", module="", q="", limit=300, turn_id=0):
        day = day or day_key()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            raise ValueError("日期格式错误")
        result = deque(maxlen=min(2000, max(1, limit)))
        with self.lock:
            files = []
            for p in self.path.iterdir():
                m = self.PATTERN.fullmatch(p.name)
                if m and m.group(1) == day and not p.is_symlink() and p.is_file():
                    files.append((int(m.group(2) or 0), p))
        # A Dashboard search can read a large daily file without blocking message logging.
        def entries():
            for _, p in sorted(files):
                try:
                    with p.open(encoding="utf-8", errors="replace") as f:
                        for line in f:
                            try:
                                item = json.loads(line)
                            except ValueError:
                                continue
                            if isinstance(item, dict):
                                yield item, line
                except OSError:
                    continue

        related = set()
        if turn_id:
            for item, _ in entries():
                if item.get("turn_id") != turn_id:
                    continue
                if item.get("code") == "turn_started":
                    related.update((item.get("scope"), seq) for seq in item.get("message_seqs", []))
                if item.get("code") in ("image_association", "image_inspect_requested"):
                    for asset in item.get("asset_ids", []):
                        if isinstance(asset, str) and (match := re.fullmatch(r"img-(\d+)-\d+", asset)):
                            related.add((item.get("scope"), int(match[1])))
        secrets = getattr(self.config, "credential_values", tuple)()
        for item, _ in entries():
            if turn_id and turn_id not in (item.get("turn_id"), item.get("related_turn_id")):
                ingress = item.get("code") in ("message_received", "addressing", "image_received", "input_received",
                                               "image_archive") or item.get("code") == "image_download" and item.get("source") == "archive"
                if not ingress or (item.get("scope"), item.get("turn_id")) not in related:
                    continue
            if level and item.get("level") != level:
                continue
            if module and item.get("module") != module:
                continue
            if q:
                item = redact(item, secrets)
            if q and q.casefold() not in dump(item).casefold():
                continue
            result.append(item)
        items = list(result)[::-1]
        if not q:
            items = redact(items, secrets)
        return {"days": self.days(), "items": items}


class BudgetExceeded(RuntimeError):
    pass


class ModelGateway:
    """One place for timeouts, accounting, soft priorities and concurrency limits."""

    def __init__(self, host, store, cfg, log):
        self.host, self.store, self.cfg, self.log = host, store, cfg, log
        self.lock = asyncio.Lock()
        self.condition = asyncio.Condition()
        self.running = 0
        self.waiting_foreground = 0
        self.reserved_pools = defaultdict(int)
        self.reserved_calls = defaultdict(int)
        self.reserved_module_tokens = defaultdict(int)
        self.reserved_private = defaultdict(int)

    async def provider(self, module: str, umo: str, config: dict | None = None) -> str:
        cfg = config or self.cfg.snapshot()
        m = cfg["models"]
        if module=="sticker_collect":
            provider=cfg["stickers"]["provider"] or m["vision_provider"]
            if not provider:
                raise ModelFailure("provider_unavailable")
            return provider
        strict_provider = {
            "vision": "vision_provider",
            "vision_observe": "vision_provider",
            "ocr": "ocr_provider",
            "web_query": "web_query_provider",
        }.get(module)
        if strict_provider:
            provider = m.get(strict_provider)
            if not provider:
                raise ModelFailure("provider_unavailable")
            return provider
        if module == "embedding":
            return m["embedding_provider"]
        preferred = m["chat_provider"] if module in REPLY_MODULES else {
            "decision": m["decision_provider"] or m["chat_provider"],
            "memory": m["memory_provider"] or m["chat_provider"],
            "style": m["style_provider"] or m["memory_provider"] or m["chat_provider"],
            "research": m["research_provider"] or m["memory_provider"] or m["chat_provider"],
        }.get(module, "")
        return preferred or await self.host.chat_provider(umo)

    async def usage_status(self):
        async with self.lock:
            day = day_key()
            usage = await self.store.call("usage_today", day)
            settings = self.cfg.snapshot()["budget"]
            pools = budget_snapshot(settings, usage,
                {pool: self.reserved_pools[(day, pool)] for pool in POOL_FIELDS})
            return usage, pools

    async def _reserve(
        self, module: str, estimate: int, background: bool, priority: bool, account=""
    ):
        d = day_key()
        async with self.lock:
            usage = await self.store.call("usage_today", d)
            live = self.cfg.snapshot()
            settings = live["budget"]
            access = live["access"]
            if account and (access["private_open"] or access["private_limits_enabled"]):
                canonical = await self.store.call("canonical_id",account)
                total, used_person = await self.store.call("private_usage_today",d,canonical)
                pending_total = pending_person = 0
                for (day, aid), value in self.reserved_private.items():
                    if day == d and value:
                        pending_total += value
                        if await self.store.call("canonical_id",aid) == canonical:
                            pending_person += value
                if (total+pending_total+estimate > access["private_daily_tokens"]
                    or used_person+pending_person+estimate > access["private_user_overrides"].get(
                        canonical,access["private_user_daily_tokens"])):
                    raise BudgetExceeded("私聊今日 Token 额度不足")
            pool = budget_pool(module)
            used = pool_used(usage, pool) + self.reserved_pools[(d, pool)]
            limit = settings[POOL_FIELDS[pool]]
            if limit < 0 or limit > 0 and (
                used + estimate > limit
                or (
                    pool == "auxiliary" and background
                    and not priority
                    and used >= limit * settings["soft_ratio"]
                )
            ):
                raise BudgetExceeded(f"今日{POOL_LABELS[pool]} Token 预算不足、停用或达到后台暂停线")

            def calls_used(task):
                return usage["modules"].get(task, 0) + self.reserved_calls[(d, task)]

            limit_module = "vision" if module == "vision_observe" else (
                "reply" if module in REPLY_MODULES else module
            )
            module_limit = settings["module_call_limits"].get(limit_module, 0)
            counted_modules = {
                "vision": ("vision", "vision_observe"),
                "reply": REPLY_MODULES,
            }.get(limit_module, (module,))
            if module_limit and sum(calls_used(task) for task in counted_modules) >= module_limit:
                raise BudgetExceeded("该模块今日调用次数已达上限")
            if module == "vision_observe":
                reply = live["reply"]
                if (
                    live["access"]["mode"] != "active"
                    or not reply["image_enabled"]
                    or reply.get("vision_strategy") != "full"
                    or calls_used(module) >= reply.get("vision_observe_daily_calls", 0)
                ):
                    raise BudgetExceeded("独立图片观察已关闭或达到每日调用上限")
            if module == "research":
                research = live["research"]
                if (not research["enabled"] or live["access"]["mode"] != "active"
                    or usage["module_tokens"].get(module,0)+self.reserved_module_tokens[(d,module)]+estimate>research["daily_tokens"]):
                    raise BudgetExceeded("自主学习独立预算不足或已停用")
            if module == "sticker_collect":
                sticker=live["stickers"]
                if live["access"]["mode"]!="active" or calls_used(module)>=sticker["daily_evaluations"]:
                    raise BudgetExceeded("表情包独立评估额度不足或插件未启用")
            self.reserved_pools[(d, pool)] += estimate
            self.reserved_calls[(d, module)] += 1
            self.reserved_module_tokens[(d,module)] += estimate
            if account:
                self.reserved_private[(d,account)] += estimate
        return d

    async def _acquire(self, background: bool):
        async with self.condition:
            if not background:
                self.waiting_foreground += 1
            acquired = False
            try:
                await self.condition.wait_for(
                    lambda: (
                        self.running
                        < self.cfg.snapshot()["models"]["max_parallel_requests"]
                        and (not background or self.waiting_foreground == 0)
                    )
                )
                self.running += 1
                acquired = True
            finally:
                if not background:
                    self.waiting_foreground -= 1
                if not acquired:
                    self.condition.notify_all()

    async def _release(self):
        async with self.condition:
            self.running -= 1
            self.condition.notify_all()

    async def _record(
        self, day, module, provider, estimate, failed, usage, elapsed, scope, failure=None, items=None, account=""
    ):
        other, cached, output, estimated = usage
        async with self.lock:
            try:
                await self.store.call(
                    "add_usage",
                    day,
                    module,
                    provider,
                    failed,
                    other,
                    cached,
                    output,
                    estimated,
                    int(elapsed * 1000),
                    private_account=account,
                )
            finally:
                pool_key = (day, budget_pool(module))
                self.reserved_pools[pool_key] = max(0, self.reserved_pools[pool_key] - estimate)
                self.reserved_calls[(day, module)] = max(
                    0, self.reserved_calls[(day, module)] - 1
                )
                self.reserved_module_tokens[(day,module)] = max(0,self.reserved_module_tokens[(day,module)]-estimate)
                if account:
                    k=(day,account)
                    self.reserved_private[k] = max(0,self.reserved_private[k]-estimate)
                    if not self.reserved_private[k]:
                        self.reserved_private.pop(k,None)
        self.log.emit(
            "TOKEN",
            "model_call",
            "INFO",
            scope=scope,
            provider=provider,
            task=module,
            budget_pool=budget_pool(module),
            input=other + cached,
            input_other=other,
            cached=cached,
            output=output,
            estimated=estimated,
            elapsed_ms=int(elapsed * 1000),
            failed=failed,
            **({"items": items} if items is not None else {}),
            **(failure.log_fields() if failure else {}),
        )

    @traced_call
    async def generate(
        self,
        module: str,
        umo: str,
        prompt: str,
        system: str,
        *,
        scope="",
        timeout=None,
        background=False,
        priority=False,
        config=None,
        tools=None,
        contexts=None,
        tool_results=None,
        images=None,
        output_reserve=300,
        force_tool=False,
        web_evidence=(),
    ):
        cfg = config or self.cfg.snapshot()
        try:
            provider = await self.provider(module, umo, cfg)
            if not provider:
                raise ModelFailure("provider_unavailable")
        except Exception as exc:
            failure = _model_failure(exc)
            self.log.emit(
                "TOKEN", "model_unavailable", scope=scope, task=module, **failure.log_fields()
            )
            raise failure from None
        # Account for repeated tool round input and persona examples. Only a conservative estimate is used for reservation.
        estimate_input = conservative_tokens(
            system + prompt + str(contexts or "") + str(tool_results or "")
        )
        estimate_input += int(900 * len(images or []))
        if tools:
            estimate_input += conservative_tokens(str(tools))
        reservation = estimate_input + output_reserve
        account = (await self.store.call("private_account",scope))[0] if scope else ""
        await self._acquire(background)
        d = None
        started = time.monotonic()
        resp = None
        failed = True
        failure = None
        try:
            d = await self._reserve(module, reservation, background, priority, account)
            for source, payload in web_evidence:
                self.log.public_web("model_evidence", scope=scope, source=source, evidence=payload)
            try:
                resp = await asyncio.wait_for(
                    self.host.generate(
                        provider,
                        prompt,
                        system,
                        tools=tools,
                        contexts=contexts,
                        tool_results=tool_results,
                        images=images,
                        **({"force_tool": True} if force_tool else {}),
                    ),
                    timeout=timeout or cfg["models"].get(
                        ("vision" if module == "vision_observe" else module) + "_timeout_seconds",
                        cfg["models"]["timeout_seconds"]),
                )
            except Exception as exc:
                failure = _model_failure(exc)
                raise failure from None
            if getattr(resp, "role", None) == "err":
                failure = _model_failure(resp)
                raise failure
            if not hasattr(resp, "completion_text"):
                failure = ModelFailure("invalid_response")
                raise failure
            failed = False
            return resp
        except BudgetExceeded:
            self.log.emit("TOKEN", "model_budget", scope=scope, task=module, provider=provider,
                          budget_pool=budget_pool(module))
            raise
        finally:
            try:
                if d:
                    usage = getattr(resp, "usage", None)
                    try:
                        other, cached, output = (
                            max(0, int(getattr(usage, field, 0) or 0))
                            for field in ("input_other", "input_cached", "output")
                        )
                    except (ValueError, TypeError, OverflowError):
                        other = cached = output = 0
                    estimated = not bool(other + cached + output)
                    if estimated:
                        other = estimate_input
                        output = (
                            conservative_tokens(
                                str(getattr(resp, "completion_text", "") or "")
                            )
                            if resp and not failed
                            else 0
                        )
                    await self._record(
                        d,
                        module,
                        provider,
                        reservation,
                        failed,
                        (other, cached, output, estimated),
                        time.monotonic() - started,
                        scope,
                        failure,
                        account=account,
                    )
            finally:
                await self._release()

    def embedding_profile(self, config=None):
        cfg = config or self.cfg.snapshot()
        pid = cfg["models"]["embedding_provider"]
        if not pid:
            return None
        describe = getattr(self.host, "embedding_metadata", None)
        if describe:
            metadata = describe(pid)
        else:
            fingerprint = self.host.embedding_fingerprint(pid)
            metadata = {"identity": fingerprint, "model": ""} if fingerprint else None
        if not metadata:
            return None
        return embedding_profile(pid, metadata, cfg["models"].get("embedding_limits", {}))

    async def embed(self, umo: str, texts: list[str], **kwargs):
        result = []
        async for _, vectors in self.embed_batches(umo, texts, **kwargs):
            result.extend(vectors)
        return result

    async def embed_batches(
        self, umo, texts, *, scope="", background=False, config=None, profile=None, authorize=None
    ):
        if not texts:
            return
        cfg = config or self.cfg.snapshot()
        if not cfg["models"]["embedding_provider"]:
            return
        profile = profile or self.embedding_profile(cfg)
        if profile is None:
            raise ModelFailure("provider_unavailable")
        expected = 0
        for start, batch in batches(profile, texts):
            vectors, dimension = await self._embed_request(
                profile, batch, cfg, scope, background, expected, authorize
            )
            expected = dimension
            yield start, vectors

    @traced_call
    async def _embed_request(self, profile, texts, cfg, scope, background, expected, authorize):
        pid = profile.provider
        estimate = sum(conservative_tokens(t) for t in texts)
        account = (await self.store.call("private_account",scope))[0] if scope else ""
        await self._acquire(background)
        d = None
        started = time.monotonic()
        failed = True
        accounted = (estimate, 0, 0, True)
        failure = None
        try:
            if self.embedding_profile() != profile or (authorize and not await authorize()):
                raise BudgetExceeded("Embedding Provider 或会话授权已变化")
            d = await self._reserve("embedding", estimate, background, False, account)
            try:
                response = await asyncio.wait_for(
                    self.host.embed(pid, texts), timeout=cfg["models"]["embedding_timeout_seconds"]
                )
                vectors = response
                if isinstance(response, EmbeddingResult):
                    vectors = response.vectors
                    if type(response.input_tokens) is int and 0 < response.input_tokens < 10**12:
                        accounted = (response.input_tokens, 0, 0, False)
                dimension = validated_vectors(vectors, len(texts), profile)
                if expected and dimension != expected:
                    raise EmbeddingProtocolError("Embedding 子批之间维度变化")
            except EmbeddingProtocolError:
                failure = ModelFailure("invalid_response")
                raise failure from None
            except Exception as exc:
                failure = _model_failure(exc)
                raise failure from None
            failed = False
            return vectors, dimension
        finally:
            try:
                if d:
                    await self._record(
                        d,
                        "embedding",
                        pid,
                        estimate,
                        failed,
                        accounted,
                        time.monotonic() - started,
                        scope,
                        failure,
                        items=len(texts),
                        account=account,
                    )
            finally:
                await self._release()
