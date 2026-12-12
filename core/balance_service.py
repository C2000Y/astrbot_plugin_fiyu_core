"""Account checks, persisted status and low-balance reminders for one engine."""
from __future__ import annotations

import asyncio
import math
from typing import TYPE_CHECKING

from .access import allowed
from .billing import BillingError, fingerprint, public_reason, validate_account
from .clock import engine_clock
from .telemetry import BalanceCheckError
from .util import now, parse_time, stamp

if TYPE_CHECKING:
    from .config import ConfigStore
    from .store import Store
    from .telemetry import DailyLog


class BalanceService:
    def __init__(self, host, store: Store, config: ConfigStore, log: DailyLog) -> None:
        self.host = host
        self.store = store
        self.config = config
        self.log = log
        self.last_balance = {"state": "未检查"}
        self.statuses = {}
        self.last_attempt = 0
        # Both the dashboard probe and a full check reject contention without queuing.
        self.lock = asyncio.Lock()

    async def restore(self) -> None:
        self.last_balance = await self.store.call(
            "get_kv", "balance_status", {"state": "未检查"}
        )
        self.statuses = await self.store.call("get_kv", "billing_status_v1", {})
        if not isinstance(self.statuses, dict):
            self.statuses = {}
        for account in self.config.snapshot()["billing"]["accounts"]:
            ident = account["id"]
            if (
                ident == "legacy-deepseek"
                and ident not in self.statuses
                and self.last_balance.get("currency") == account["unit"]
                and "amount" in self.last_balance
            ):
                self.statuses[ident] = {
                    **self.last_balance,
                    "fingerprint": fingerprint(account),
                    "state": "过期",
                    "last_success": parse_time(self.last_balance.get("checked_at")) or 0,
                    "attempted_ts": 0,
                }

    def _prior(self, ident: str, signature: str) -> dict:
        prior = self.statuses.get(ident, {})
        return prior if prior.get("fingerprint") == signature else {}

    def billing_rows(self, cfg: dict) -> list[dict]:
        rows = []
        for account in cfg["billing"]["accounts"]:
            prior = self._prior(account["id"], fingerprint(account))
            fields = ("id", "name", "provider", "kind", "unit", "enabled")
            row = {**prior, **{key: account[key] for key in fields}}
            row["state"] = prior.get("state", "未检查") if account["enabled"] else "未启用"
            if (
                row["state"] in ("正常", "余额低")
                and now() - row.get("last_success", 0) > account["interval_minutes"] * 120
            ):
                row["state"] = "过期"
            rows.append(row)
        return rows

    def balance_due(self, cfg: dict) -> bool:
        return any(
            row["enabled"]
            and now() - row.get("attempted_ts", 0) >= account["interval_minutes"] * 60
            for account, row in zip(cfg["billing"]["accounts"], self.billing_rows(cfg))
        )

    async def test_account(self, account: dict) -> dict | None:
        """Probe a draft without updating status, frequency or alerts. None means busy."""
        if self.lock.locked():
            return None
        async with self.lock:
            return await self.query_account(account)

    async def query_account(self, account: dict) -> dict:
        """Perform one read. The probe or batch caller owns the shared lock."""
        account = validate_account(account)
        if hasattr(self.host, "balance_account"):
            value = await self.host.balance_account(account)
        elif account["parser"] == "deepseek":
            value = await self.host.balance(account["provider"], account["unit"])
        else:
            raise BillingError("宿主不支持此余额认证方式")
        if (
            not isinstance(value, dict)
            or type(value.get("amount")) not in (int, float)
            or not math.isfinite(value["amount"])
            or abs(value["amount"]) > 1e18
            or value.get("currency") != account["unit"]
        ):
            raise BalanceCheckError("payload")
        result = {"amount": value["amount"], "currency": account["unit"]}
        if type(value.get("available")) is bool:
            result["available"] = value["available"]
        return result

    async def _balance_notify(self, account: dict, status: dict, cfg: dict) -> None:
        key = "balance_last_alert"
        if account["id"] != "legacy-deepseek":
            key += ":" + account["id"]
        if status["state"] == "正常":
            await self.store.call("set_kv", key, 0)
            return
        if (
            status["state"] != "余额低"
            or cfg["access"]["mode"] != "active"
            or not account["target_umo"]
        ):
            return
        target = await self.store.call("get_session_by_umo", account["target_umo"])
        prev = await self.store.call("get_kv", key, 0)
        if not target or not allowed(target, cfg) or now() - prev < account["remind_hours"] * 3600:
            return
        mention = account["mention_id"] if target["kind"] == "group" else ""
        if mention and not await self.store.call("person", target["scope"], mention):
            mention = ""
        unit_label = {"balance": "余额", "credits": "剩余积分", "key_quota": "Key 剩余额度"}[account["kind"]]
        text = (
            f"{account['name']} 的{unit_label}只剩 {status['amount']:.2f} "
            f"{status['currency']}，记得检查额度哦。"
        )
        if await self.host.notify(account["target_umo"], text, mention):
            await self.store.call("set_kv", key, now())
            self.log.emit("BALANCE", "low_balance_notification", scope=target["scope"])

    async def _read_status(self, account: dict, prior: dict) -> dict:
        try:
            value = await self.query_account(account)
            if (
                type(value.get("amount")) not in (int, float)
                or not math.isfinite(value["amount"])
                or value.get("currency") != account["unit"]
            ):
                raise BalanceCheckError("payload")
            low = value["amount"] < account["threshold"] or value.get("available") is False
            return {
                "state": "余额低" if low else "正常",
                **value,
                "last_success": now(),
                "checked_at": stamp(),
            }
        except Exception as exc:
            status = {
                **prior,
                "state": "余额查询失败",
                "checked_at": stamp(),
                "exception": type(exc).__name__,
                "reason": public_reason(exc),
            }
            self.log.emit(
                "BALANCE", "check_failed", "WARNING",
                reason=status["reason"], exception=type(exc).__name__,
            )
            return status

    async def _save_status(self, ident: str, status: dict, accounts: list[dict]) -> None:
        self.statuses[ident] = status
        active_ids = {account["id"] for account in accounts}
        self.statuses = {key: value for key, value in self.statuses.items() if key in active_ids}
        await self.store.call("set_kv", "billing_status_v1", self.statuses)
        if ident == "legacy-deepseek":
            self.last_balance = status
            await self.store.call("set_kv", "balance_status", status)

    @engine_clock
    async def check_balance(self, force: bool = True) -> dict:
        cfg = self.config.snapshot()
        accounts = cfg["billing"]["accounts"]
        if not any(account["enabled"] for account in accounts):
            return {"state": "未启用余额账户", "accounts": []}
        if self.lock.locked():
            return {"state": "检查中"}
        async with self.lock:
            self.last_attempt = now()
            results = []
            for account in accounts:
                ident = account["id"]
                signature = fingerprint(account)
                prior = self._prior(ident, signature)
                if not account["enabled"] or (
                    not force and now() - prior.get("attempted_ts", 0) < account["interval_minutes"] * 60
                ):
                    continue
                attempted = now()
                status = await self._read_status(account, prior)
                status.update(fingerprint=signature, attempted_ts=attempted)
                # A provider read may outlive the account mapping that authorized it.
                live = self.config.snapshot()
                live_accounts = live["billing"]["accounts"]
                current = next(
                    (a for a in live_accounts if a["id"] == ident and a["enabled"]), None
                )
                if not current or fingerprint(current) != signature:
                    continue
                await self._save_status(ident, status, live_accounts)
                results.append(status)
                if status["state"] in ("正常", "余额低"):
                    try:
                        await self._balance_notify(current, status, live)
                    except Exception as exc:
                        self.log.emit("BALANCE", "notify_failed", "WARNING", exception=type(exc).__name__)
            rows = self.billing_rows(self.config.snapshot())
            if len(results) == 1:
                return {**results[0], "accounts": rows}
            failed = any(result["state"] == "余额查询失败" for result in results)
            return {
                "state": "部分查询失败" if failed else "检查完成",
                "checked": len(results),
                "accounts": rows,
            }
