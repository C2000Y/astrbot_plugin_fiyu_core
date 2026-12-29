from __future__ import annotations

import asyncio
import logging
import sqlite3
from pathlib import Path

from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools
from astrbot.api.web import json_response, request

from .core.budget import budget_pool
from .core.credential_protection import redact
from .core.config import ConfigError, defaults
from .core.clock import clock_scope
from .core.billing import public_reason
from .core.engine import Engine
from .core.groups import GroupDirectory, group_names, group_ref, named_directory, session_names
from .core.memory import manual_proposal
from .core.media_input import converter_status
from .core.persona_merge import PersonaMerge
from .core.session_config import PRESETS
from .core.util import day_key, clean, dump, contains_dsml, unsafe_secret
from .core.telemetry import BudgetExceeded, ModelFailure
from .core.usage_view import priced
from .core.identity import canonical_global_id
from .host import AstrHost

PLUGIN_NAME = "astrbot_plugin_fiyu_core"
SUPPORTED_ADAPTERS = (filter.PlatformAdapterType.QQOFFICIAL
                      | filter.PlatformAdapterType.QQOFFICIAL_WEBHOOK
                      | filter.PlatformAdapterType.AIOCQHTTP)
if hasattr(filter.PlatformAdapterType, "WEIXIN_OC"):
    SUPPORTED_ADAPTERS |= filter.PlatformAdapterType.WEIXIN_OC


def fail(message, status=400):
    return json_response({"ok": False, "error": redact(str(message))}, status_code=status)


class FiyuCore(Star):
    """Standalone chat engine with an authenticated AstrBot Plugin View."""

    def __init__(self, context: Context):
        super().__init__(context)
        self.engine: Engine | None = None
        self._initializing = asyncio.Lock()

    async def initialize(self):
        async with self._initializing:
            if self.engine and self.engine.running:
                return
            root = StarTools.get_data_dir(PLUGIN_NAME)
            self.engine = await asyncio.to_thread(
                Engine,
                Path(root),
                AstrHost(self.context, root),
                getattr(self, "logger", logging.getLogger("astrbot")),
            )
            await self.engine.start()
            self._register_routes()

    async def terminate(self):
        if self.engine:
            await self.engine.stop()

    @filter.platform_adapter_type(
        SUPPORTED_ADAPTERS
    )
    @filter.event_message_type(filter.EventMessageType.ALL, priority=90)
    async def receive(self, event: AstrMessageEvent):
        if self.engine and self.engine.running:
            try:
                await self.engine.on_event(event)
            except Exception as e:
                self.engine.log.emit(
                    "CHAT", "ingest_failed", "ERROR", exception=type(e).__name__
                )

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("fiyu_id", priority=100)
    async def show_id(self, event: AstrMessageEvent):
        """查看配置所需的真实平台 ID、UMO 和当前发送者 ID。"""
        yield event.plain_result(
            f"平台：{event.get_platform_name()} / {event.get_platform_id()}\n群 OpenID：{event.get_group_id() or '私聊'}\n发送者 ID：{event.get_sender_id()}\nUMO：{event.unified_msg_origin}"
        )
        event.stop_event()

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("fiyu_status", priority=100)
    async def show_status(self, event: AstrMessageEvent):
        """查看聊天引擎状态。"""
        if not self.engine:
            yield event.plain_result("Fiyu Core 未就绪。")
        else:
            s = await self.engine.overview()
            yield event.plain_result(
                f"Fiyu Core v{s['version']} · {s['mode']}\n今日消息：{s['totals']['today'].get('received', 0)}，回复：{s['totals']['today'].get('replied', 0)}\nToken：{s['usage']['tokens']}，等待：{s['queue']}\n请从 AstrBot 插件详情 → 可视化视图 → dashboard 配置。"
            )
        event.stop_event()

    @filter.command("fiyu_habit_on", priority=100)
    async def enable_own_habits(self,event: AstrMessageEvent):
        """同意在当前群归纳自己公开分享的非敏感习惯。"""
        message=await self.engine.habit_consent(event,True) if self.ready() else "Fiyu Core 未就绪。"
        yield event.plain_result(message)
        event.stop_event()

    @filter.command("fiyu_habit_off", priority=100)
    async def disable_own_habits(self,event: AstrMessageEvent):
        """撤回本人的习惯归纳授权并清除相关派生记录。"""
        message=await self.engine.habit_consent(event,False) if self.ready() else "Fiyu Core 未就绪。"
        yield event.plain_result(message)
        event.stop_event()

    def _dashboard_owner(self) -> bool:
        """The host authenticates. All Fiyu routes manage a shared instance."""
        try:
            owner = self.context.get_config()["dashboard"]["username"]
            return (isinstance(owner, str) and bool(owner.strip())
                    and request.plugin_name == PLUGIN_NAME
                    and request.username == owner)
        except Exception:
            # Missing request context or unavailable host configuration.
            return False

    def _register_routes(self):
        endpoints = {
            "overview": (self.api_overview, "GET"),
            "external_data": (self.api_external_data, "GET"),
            "web/status": (self.api_web_status, "GET"),
            "web/provider/save": (self.api_save_web_provider, "POST"),
            "web/action": (self.api_web_action, "POST"),
            "config": (self.api_config, "GET"),
            "config/defaults": (self.api_defaults, "GET"),
            "config/share": (self.api_share_config, "POST"),
            "config/validate": (self.api_validate_config, "POST"),
            "ui/preferences": (self.api_ui_preferences, "POST"),
            "config/save": (self.api_save_config, "POST"),
            "config/restore": (self.api_restore_config, "POST"),
            "config/presets": (self.api_presets, "GET"),
            "config/presets/action": (self.api_preset_action, "POST"),
            "stickers": (self.api_stickers, "GET"),
            "stickers/preview": (self.api_sticker_preview, "GET"),
            "stickers/action": (self.api_sticker_action, "POST"),
            "sessions": (self.api_sessions, "GET"),
            "directory": (self.api_directory, "GET"),
            "groups": (self.api_groups, "GET"),
            "groups/members": (self.api_group_members, "GET"),
            "groups/save": (self.api_group_save, "POST"),
            "media/status": (self.api_media_status, "GET"),
            "media/test": (self.api_media_test, "POST"),
            "media/dependencies/install": (self.api_media_install, "POST"),
            "users": (self.api_users, "GET"),
            "users/save": (self.api_save_user, "POST"),
            "users/identities": (self.api_identities, "GET"),
            "users/identity/save": (self.api_save_identity, "POST"),
            "users/identity/link": (self.api_identity_link, "POST"),
            "users/identity/profile": (self.api_identity_profile, "POST"),
            "users/identity/private_limit": (self.api_private_limit, "POST"),
            "users/legacy_preview": (self.api_legacy_preview, "POST"),
            "users/legacy_apply": (self.api_legacy_apply, "POST"),
            "personas/merge_options": (self.api_persona_merge_options, "GET"),
            "personas/merge_preview": (self.api_persona_merge_preview, "POST"),
            "personas/merge_apply": (self.api_persona_merge_apply, "POST"),
            "memories": (self.api_memories, "GET"),
            "memories/versions": (self.api_versions, "GET"),
            "memories/save": (self.api_save_memory, "POST"),
            "memories/action": (self.api_memory_action, "POST"),
            "styles": (self.api_styles, "GET"),
            "styles/action": (self.api_style_action, "POST"),
            "research": (self.api_research, "GET"),
            "research/action": (self.api_research_action, "POST"),
            "relay": (self.api_relay, "GET"),
            "usage": (self.api_usage, "GET"),
            "logs": (self.api_logs, "GET"),
            "action": (self.api_action, "POST"),
            "action/status": (self.api_action_status, "GET"),
            "billing/test": (self.api_billing_test, "POST"),
        }
        for path, (fn, method) in endpoints.items():
            async def wrapped(fn=fn):
                if not self._dashboard_owner():
                    return fail("需要管理权限", 403)
                with clock_scope(self.engine.config.clock if self.engine else None):
                    return await fn()
            self.context.register_web_api(
                f"/{PLUGIN_NAME}/{path}", wrapped, [method], f"Fiyu Core {path}"
            )

    @staticmethod
    async def body():
        obj = await request.json(default=None)
        if not isinstance(obj, dict):
            raise ValueError("需要 JSON 对象")
        return obj

    @staticmethod
    def q(key, default="", limit=240):
        return str(request.query.get(key, default) or "")[:limit]

    @staticmethod
    def qint(key, default, low, high):
        try:
            return max(low, min(high, int(request.query.get(key, default))))
        except (TypeError, ValueError):
            return default

    def ready(self):
        return self.engine and self.engine.running

    async def api_overview(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        return json_response(await self.engine.overview(include_external=self.q("external","1")!="0"))

    async def api_external_data(self):
        if not self.ready():
            return fail("插件未就绪",503)
        return json_response(await self.engine.external_data())

    async def _web_profile(self,scope):
        if not scope:
            return None
        session=await self.engine.store.call("get_session",scope)
        if not session:
            raise ValueError("会话不存在")
        return session["umo"]

    async def api_web_status(self):
        if not self.ready():
            return fail("插件未就绪",503)
        try:
            umo=await self._web_profile(self.q("scope"))
            return json_response(await asyncio.to_thread(self.engine.web.status,self.engine.config.snapshot(),umo))
        except ValueError as exc:
            return fail(exc)

    async def api_save_web_provider(self):
        if not self.ready():
            return fail("插件未就绪",503)
        try:
            body=await self.body()
            saved=await asyncio.to_thread(self.engine.config.save_web_provider,
                body.get("provider"),body.get("changes"),body.get("revision"))
            self.engine.log.emit("CONFIG","web_provider_saved",provider=body["provider"])
            return json_response({"ok":True,**saved})
        except (ValueError,TypeError) as exc:
            return fail(exc)
        except OSError:
            return fail("配置写入失败，请检查磁盘和权限",500)

    async def api_web_action(self):
        if not self.ready():
            return fail("插件未就绪",503)
        from .core.web_config import PROVIDERS
        try:
            body=await self.body()
            action=body.get("action")
            provider=body.get("provider")
            scope=body.get("scope","")
            if not isinstance(scope,str) or len(scope)>100:
                return fail("会话参数无效")
            if provider not in PROVIDERS:
                return fail("未知联网供应商")
            umo=await self._web_profile(scope)
            service=self.engine.web
            cfg=self.engine.config.snapshot()
            if action in ("set_key","clear_key"):
                value=body.get("key") if action=="set_key" else ""
                if action=="set_key" and (not isinstance(value,str) or not value.strip()):
                    return fail("请输入非空密钥")
                await asyncio.to_thread(service.credentials.set,provider,value)
                result={"status":"saved" if value else "cleared"}
            elif action=="refresh":
                result=await service.refresh(cfg,provider=provider,umo=umo,force=True)
            elif action=="probe":
                result=await service.probe(cfg,provider,umo)
            else:
                return fail("未知联网管理操作")
            return json_response({"ok":True,"result":result,
                "web":await asyncio.to_thread(service.status,self.engine.config.snapshot(),umo)})
        except (ValueError,TypeError):
            return fail("联网管理参数无效或独立密钥文件存在问题")
        except OSError:
            return fail("联网管理保存失败，请检查数据目录权限",500)

    async def api_presets(self):
        if not self.ready():
            return fail("插件未就绪",503)
        return json_response(await asyncio.to_thread(self.engine.presets.info))

    async def api_preset_action(self):
        if not self.ready():
            return fail("插件未就绪",503)
        try:
            body=await self.body()
            if body.get("scope") and not await self.engine.store.call("get_session",body["scope"]):
                return fail("会话不存在")
            result=await asyncio.to_thread(self.engine.presets.action,body)
            return json_response({"ok":True,**result})
        except (ValueError,TypeError) as exc:
            return fail(exc)
        except OSError:
            return fail("预设保存失败，请检查磁盘和权限",500)

    async def api_stickers(self):
        if not self.ready():
            return fail("插件未就绪",503)
        cfg=self.engine.config.snapshot()
        lib=self.engine.stickers.library
        result=await asyncio.to_thread(lib.page,cfg,query=self.q("q"),scope=self.q("scope"),
            persona=self.q("persona"),sort=self.q("sort","score"),offset=self.qint("offset",0,0,100000),
            limit=self.qint("limit",18,1,24))
        result["sends"]=await asyncio.to_thread(lib.history)
        for row in result["items"]:
            row["authorized"]=await self.engine.stickers.eligible(row,cfg,automatic=False)
            row.pop("uid",None)
        usage=await self.engine.store.call("usage_today",day_key())
        result["status"].update(daily_evaluations=cfg["stickers"]["daily_evaluations"],
            evaluated_today=usage["modules"].get("sticker_collect",0),queue=self.engine.stickers.queue.qsize())
        return json_response(result)

    async def api_sticker_preview(self):
        if not self.ready():
            return fail("插件未就绪",503)
        try:
            return json_response({"image":await asyncio.to_thread(self.engine.stickers.library.preview,self.q("id"))})
        except (ValueError,OSError) as exc:
            return fail(exc)

    async def api_sticker_action(self):
        if not self.ready():
            return fail("插件未就绪",503)
        try:
            b=await self.body()
            action=b.get("action");ident=str(b.get("id",""))
            service=self.engine.stickers
            if action=="add":
                value=await service.manual_add(b.get("scope",""),b.get("image",""),b.get("label",""),
                    b.get("score",80),b.get("tags",[]))
            elif action=="rescore":
                value=await service.rescore(ident)
            else:
                value=await asyncio.to_thread(service.library.change,ident,action,blocked=b.get("blocked") is True)
            return json_response({"ok":True,**value})
        except BudgetExceeded:
            return fail("今日表情包评估预算不足")
        except ModelFailure as exc:
            return fail("评估/图片不可用："+exc.category)
        except (ValueError,TypeError,OSError) as exc:
            return fail(exc)

    async def api_config(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        try:
            result = await asyncio.to_thread(self.engine.config.info)
        except (ValueError, OSError):
            return fail("无法安全读取配置，请检查凭据索引与权限", 503)
        try:
            result["options"] = await self.engine.host.options()
        except Exception:
            result["options"] = {}
        result["presets"] = PRESETS
        from . import __version__
        result["version"] = __version__
        return json_response(result)

    async def api_defaults(self):
        return json_response({"config": defaults()})

    async def api_share_config(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        try:
            obj = await self.body()
            draft = obj.get("config")
            if not isinstance(draft, dict):
                raise ValueError
            projected = await asyncio.to_thread(self.engine.config.share, draft)
            return json_response({"ok": True, "config": projected})
        except (OSError, ValueError, TypeError, RecursionError):
            return fail("无法安全导出，请检查配置、凭据索引与权限")

    async def api_validate_config(self):
        if not self.ready():
            return fail("插件未就绪",503)
        try:
            obj=await self.body()
            return json_response({"ok":True,"config":await asyncio.to_thread(self.engine.config.validate_preview, obj.get("config"))})
        except (ValueError,TypeError) as exc:
            return fail(exc if isinstance(exc,ValueError) else "配置格式错误")

    async def api_ui_preferences(self):
        if not self.ready():
            return fail("插件未就绪",503)
        try:
            obj=await self.body()
            prefs=await asyncio.to_thread(self.engine.config.set_ui_preference,obj.get("key"),obj.get("value"))
            return json_response({"ok":True,"ui_preferences":prefs})
        except (ValueError,TypeError,OSError):
            return fail("界面偏好保存失败")

    async def api_save_config(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        try:
            obj = await self.body()
            result = await asyncio.to_thread(
                self.engine.config.save, obj.get("config"), str(obj.get("revision", ""))
            )
            self.engine.log.emit("CONFIG", "saved")
            return json_response({"ok": True, **result})
        except (ConfigError, ValueError) as e:
            return fail(e)
        except OSError:
            return fail("配置写入失败，请检查磁盘和权限", 500)

    async def api_restore_config(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        try:
            obj = await self.body()
            result = await asyncio.to_thread(
                self.engine.config.restore,
                str(obj.get("backup", "")),
                str(obj.get("revision", "")),
            )
            self.engine.log.emit("CONFIG", "restored")
            return json_response({"ok": True, **result})
        except (ValueError, OSError) as e:
            return fail("备份不可用" if isinstance(e, OSError) else e)

    async def api_sessions(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        cfg = self.engine.config.snapshot()
        rows = await self.engine.store.call("sessions")
        return json_response({"items": [session_names(row, cfg) for row in rows]})

    async def api_directory(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        directory = await self.engine.store.call("selection_directory")
        cfg = self.engine.config.snapshot()
        return json_response(named_directory(directory, cfg))

    async def api_groups(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        groups = GroupDirectory(self.engine.store, self.engine.config)
        return json_response(await asyncio.to_thread(groups.list, self.q("q"),
            self.qint("offset", 0, 0, 1000000), self.qint("limit", 50, 1, 100)))

    async def api_group_members(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        try:
            groups = GroupDirectory(self.engine.store, self.engine.config)
            return json_response(await asyncio.to_thread(groups.members, self.q("umo", limit=320), self.q("q"),
                self.qint("offset", 0, 0, 1000000), self.qint("limit", 60, 1, 200)))
        except ValueError as exc:
            return fail(exc)

    async def api_group_save(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        try:
            obj = await self.body()
            if set(obj) != {"umo", "name", "revision"}:
                return fail("群聊档案仅支持修改显示名称")
            groups = GroupDirectory(self.engine.store, self.engine.config)
            result = await asyncio.to_thread(groups.save_label, obj["umo"], obj["name"], obj["revision"])
            self.engine.log.emit("CONFIG", "group_label_saved")
            return json_response({"ok": True, "revision": result["revision"]})
        except ValueError as exc:
            return fail(exc)
        except OSError:
            return fail("配置写入失败，请检查磁盘和权限", 500)

    async def api_media_status(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        cfg = self.engine.config.snapshot()
        credentials = self.engine.conversation_media.credentials
        dependencies = await asyncio.to_thread(self.engine.dependencies.status, cfg)
        return json_response({"items": [credentials.describe(kind, cfg) for kind in ("image", "stt", "tts", "omni")],
                              "jobs": self.engine.media_jobs.overview(),
                              "preprocessing": {**converter_status(availability=dependencies),
                                                **dependencies}})

    async def api_media_install(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        try:
            obj = await self.body()
            if obj != {"confirm": True}:
                return fail("请明确确认安装")
            manager = self.engine.dependencies
            current = await asyncio.to_thread(manager.status)
            return json_response(manager.start(self.engine.spawn, current=current))
        except ValueError as exc:
            return fail(exc)

    async def api_media_test(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        obj = await self.body()
        kind = obj.get("kind")
        if kind not in ("image", "stt", "tts", "omni"):
            return fail("未知媒体能力")
        cfg = self.engine.config.snapshot()
        result = await self.engine.conversation_media.credentials.probe(kind, cfg)
        self.engine.log.emit("MEDIA", "connection_probe", task=kind, status=result.get("probe","unknown"),
                             backend=result.get("backend", ""), http_status=result.get("http_status"))
        return json_response(result)

    async def api_users(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        items = await self.engine.store.call(
            "list_people",
            self.q("scope"),
            self.q("q"),
            self.qint("offset", 0, 0, 1000000),
            self.qint("limit", 80, 1, 200),
        )
        return json_response({"items": items})

    async def api_identities(self):
        if not self.ready():
            return fail("插件未就绪",503)
        items=await self.engine.store.call("list_identities",self.q("scope"),self.q("q"),
            self.qint("offset",0,0,1000000),self.qint("limit",80,1,200))
        try:
            info = await asyncio.to_thread(self.engine.config.info)
        except (ValueError, OSError):
            return fail("无法安全读取配置，请检查凭据索引与权限", 503)
        cfg = info["config"]
        private = {r["identity_id"]:r for r in await self.engine.store.call("private_usage_rows",day_key())}
        access = cfg["access"]
        selected_scope=self.q("scope")
        active={}
        if hasattr(self.engine.host,"current_persona_id"):
            # Framework persona lookup, once per actual UMO, not a model call.
            sessions={m["umo"]:m for item in items for m in item.get("memberships",[])
                      if not selected_scope or m["scope"]==selected_scope}
            semaphore=asyncio.Semaphore(8)
            async def resolve(m):
                async with semaphore:
                    try:
                        return m["umo"], await self.engine.host.current_persona_id(m["umo"],m["platform"],cfg)
                    except Exception:
                        return m["umo"], None
            active=dict(await asyncio.gather(*(resolve(m) for m in list(sessions.values())[:200])))
        for item in items:
            for member in item.get("memberships", []):
                member.update(group_names(member, cfg))
            gid=item["identity_id"]
            members=[m for m in item.get("memberships",[]) if not selected_scope or m["scope"]==selected_scope]
            item["active_personas"]=sorted({active[m["umo"]] for m in members if active.get(m["umo"])})
            item["active_personas_known"]=bool(members) and all(active.get(m["umo"]) for m in members)
            item["private_budget"] = {
                "used":private.get(gid,{}).get("tokens",0), "override":access["private_user_overrides"].get(gid),
                "limit":access["private_user_overrides"].get(gid,access["private_user_daily_tokens"]),
                "enabled":access["private_open"] or access["private_limits_enabled"],
                "config_revision":info["revision"]}
        return json_response({"items":items,"ui_preferences":info["ui_preferences"],"instance_id":info["instance_id"]})

    async def api_identity_link(self):
        if not self.ready():
            return fail("插件未就绪",503)
        try:
            obj=await self.body()
            source,target=(canonical_global_id(obj.get(k)) for k in ("source","target"))
            action=obj.get("action")
            if (not source or not target or source==target or obj.get("confirm") is not True
                    or action not in ("bind","unbind","share")
                    or type(obj.get("share_private",False)) is not bool
                    or any(type(obj.get(k)) is not int for k in ("source_revision","target_revision"))):
                raise ValueError("请明确选择两个账号、操作及知情授权")
            await self.engine.store.call("link_identity",source,target,
                share_private=obj.get("share_private",False),unlink=action=="unbind",share_only=action=="share",
                revisions={source:obj["source_revision"],target:obj["target_revision"]},
                display_name=obj.get("display_name") if action=="bind" else None)
            self.engine.log.emit("USER","identity_"+action)
            return json_response({"ok":True})
        except (ValueError,sqlite3.IntegrityError) as exc:
            return fail(exc if isinstance(exc,ValueError) else "身份关联冲突，请刷新后重试")

    async def api_private_limit(self):
        if not self.ready():
            return fail("插件未就绪",503)
        try:
            obj=await self.body()
            gid=canonical_global_id(obj.get("identity_id"))
            value=obj.get("daily_tokens")
            if not gid or (value is not None and (type(value) is not int or not 0<=value<=10000000)):
                raise ValueError("专属额度范围为 0～10000000，空值继承默认")
            if not await self.engine.store.call("identity_revisions",[gid]) or (
                    await self.engine.store.call("canonical_id",gid))!=gid:
                raise ValueError("请选择当前统一身份")
            cfg=self.engine.config.snapshot()
            overrides=cfg["access"]["private_user_overrides"]
            if value is None:
                overrides.pop(gid,None)
            else:
                overrides[gid]=value
            await asyncio.to_thread(self.engine.config.save,cfg,obj.get("revision"))
            self.engine.log.emit("CONFIG","private_limit_saved")
            return json_response({"ok":True})
        except ValueError as exc:
            return fail(exc)

    async def api_identity_profile(self):
        if not self.ready():
            return fail("插件未就绪",503)
        try:
            obj=await self.body()
            gid=canonical_global_id(obj.get("identity_id"))
            persona=obj.get("persona")
            action=obj.get("action")
            allowed_actions = ("generate", "save", "clear", "approve_pending", "reject_pending", "rollback")
            if not gid or not isinstance(persona,str) or len(persona)>160 or action not in allowed_actions:
                raise ValueError("认知概述请求无效")
            cfg=self.engine.config.snapshot()
            if action=="generate":
                if obj.get("confirm") is not True:
                    raise ValueError("生成认知卡将消耗辅助模型 Token，需要确认")
                existing = await self.engine.store.call("get_identity_profile", gid, persona)
                result = await self.engine.cognition.generate_card(gid, persona, cfg, existing=existing, background=False)
                return json_response(result)
            revision=obj.get("revision")
            if type(revision) is not int or revision<0:
                raise ValueError("认知卡版本无效，请刷新")
            if action == "approve_pending":
                if obj.get("confirm") is not True:
                    raise ValueError("确认生效需要明确确认")
                await self.engine.store.call("approve_pending_profile", gid, persona, revision)
                self.engine.log.emit("USER", "profile_approve_pending")
                return json_response({"ok": True})
            if action == "reject_pending":
                await self.engine.store.call("reject_pending_profile", gid, persona, revision)
                self.engine.log.emit("USER", "profile_reject_pending")
                return json_response({"ok": True})
            if action == "rollback":
                if obj.get("confirm") is not True:
                    raise ValueError("回退认知卡需要确认")
                await self.engine.store.call("rollback_identity_profile", gid, persona, revision)
                self.engine.log.emit("USER", "profile_rollback")
                return json_response({"ok": True})
            if action=="clear":
                if obj.get("confirm") is not True:
                    raise ValueError("清除概述需要确认")
                await self.engine.store.call("save_identity_profile",gid,persona,"",[],revision)
                self.engine.log.emit("USER","profile_clear")
                return json_response({"ok":True})
            summary=obj.get("summary")
            sources=obj.get("sources",[])
            if (not isinstance(summary,str) or not summary.strip() or len(summary)>1600
                    or clean(summary,1600)!=summary.strip() or contains_dsml(summary) or unsafe_secret(summary)
                    or not isinstance(sources,list) or len(sources)>50 or any(
                    not isinstance(s,dict) or type(s.get("id")) is not int or type(s.get("revision")) is not int for s in sources)):
                raise ValueError("概述或来源格式无效")
            sources=[{"id":s["id"],"revision":s["revision"]} for s in sources]
            card = obj.get("card") if isinstance(obj.get("card"), dict) else None
            first_impression = obj.get("first_impression") if isinstance(obj.get("first_impression"), str) else None
            change_note = clean(obj.get("change_note", ""), 260) if isinstance(obj.get("change_note"), str) else ""
            existing = await self.engine.store.call("get_identity_profile", gid, persona)
            history = list((existing or {}).get("history") or [])
            if change_note:
                from .core.util import now as now_ts
                history.append({"at": now_ts(), "change": change_note, "source_ids": [s["id"] for s in sources]})
            await self.engine.store.call(
                "save_identity_profile", gid, persona, summary, sources, revision,
                card=card, first_impression=first_impression, history=history[-30:],
            )
            self.engine.log.emit("USER","profile_"+action)
            return json_response({"ok":True})
        except BudgetExceeded:
            return fail("辅助模型预算不足，未生成概述")
        except ModelFailure:
            return fail("概述模型调用失败，请检查 Provider 与运行日志")
        except (ValueError,sqlite3.IntegrityError) as exc:
            return fail(exc if isinstance(exc,ValueError) else "概述保存冲突，请刷新")

    async def api_save_identity(self):
        if not self.ready():
            return fail("插件未就绪",503)
        try:
            obj=await self.body()
            await self.engine.store.call("edit_identity",str(obj.get("identity_id","")),obj)
            self.engine.log.emit("USER","identity_edited")
            return json_response({"ok":True})
        except ValueError as e:
            return fail(e)

    async def api_save_user(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        try:
            obj = await self.body()
            await self.engine.store.call(
                "edit_person", str(obj.get("scope", "")), str(obj.get("uid", "")), obj
            )
            self.engine.log.emit("USER", "edited")
            return json_response({"ok": True})
        except ValueError as e:
            return fail(e)

    async def api_memories(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        items = await self.engine.store.call(
            "list_memories",
            self.q("scope"),
            self.q("q"),
            self.q("kind"),
            self.q("state"),
            self.qint("offset", 0, 0, 1000000),
            self.qint("limit", 60, 1, 150),
        )
        return json_response({"items": items,"actions":{k:v for k,v in self.engine.actions.items() if k=="memory_flush"}})

    async def api_legacy_preview(self):
        if not self.ready():
            return fail("插件未就绪",503)
        try:
            p=await self.body()
            result=await self.engine.store.call("legacy_preview",str(p.get("scope","")),str(p.get("ref","")),str(p.get("old","")),str(p.get("name","")))
            return json_response({"ok":True,**result})
        except ValueError as e:
            return fail(e)

    async def api_legacy_apply(self):
        if not self.ready():
            return fail("插件未就绪",503)
        try:
            p=await self.body()
            if p.get("confirm") is not True or type(p.get("rename_display",False)) is not bool:
                raise ValueError("需要确认预览结果")
            result=await self.engine.store.call("legacy_apply",str(p.get("scope","")),str(p.get("ref","")),str(p.get("old","")),str(p.get("name","")),str(p.get("revision","")),p.get("selected"),p.get("rename_display",False))
            self.engine.log.emit("USER","legacy_titles_migrated",count=result["changed"])
            return json_response({"ok":True,**result})
        except ValueError as e:
            return fail(e)

    async def api_persona_merge_options(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        merger = PersonaMerge(self.engine.store, self.engine.config)
        return json_response(await asyncio.to_thread(merger.options))

    async def api_persona_merge_preview(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        try:
            merger = PersonaMerge(self.engine.store, self.engine.config)
            return json_response({"ok": True, **await asyncio.to_thread(merger.preview, await self.body())})
        except ValueError as exc:
            return fail(exc)
        except sqlite3.Error:
            return fail("读取人格数据失败，请检查数据库后重新预览", 500)

    async def api_persona_merge_apply(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        try:
            merger = PersonaMerge(self.engine.store, self.engine.config)
            result = await asyncio.to_thread(merger.apply, await self.body())
            self.engine.log.emit("MEMORY", "persona_merge_applied",
                                 count=sum(result["counts"][key] for key in
                                           ("people", "memories", "relationships", "styles", "research", "interactions")))
            return json_response({"ok": True, **result})
        except ValueError as exc:
            return fail(exc)
        except (OSError, sqlite3.Error):
            return fail("人格合并写入失败。请检查数据库和存储空间后重新预览", 500)

    async def api_research(self):
        if not self.ready():
            return fail("插件未就绪",503)
        config=self.engine.config.snapshot()
        rows=await self.engine.store.call("research_notes",self.q("persona"),False,self.qint("limit",60,1,100),self.qint("offset",0,0,1000000),self.q("q"))
        return json_response({"items":rows,"runs":await self.engine.store.call("research_runs",40),
            "overview":await self.engine.store.call("research_overview"),"settings":config["research"],
            "tokens":(await self.engine.store.call("usage_today",day_key()))["module_tokens"].get("research",0),
            "source_status":await self.engine.research.source_status(config),
            "actions":{k:v for k,v in self.engine.actions.items() if k in ("research_once","research_probe")}})

    async def api_research_action(self):
        if not self.ready():
            return fail("插件未就绪",503)
        try:
            p=await self.body()
            nid,action=p.get("id"),p.get("action")
            if type(nid) is not int or nid<=0 or action not in ("archive","restore","delete"):
                raise ValueError("无效笔记操作")
            if action=="delete" and p.get("confirm") is not True:
                raise ValueError("删除需要明确确认")
            ok=await self.engine.store.call("research_note_action",nid,action)
            return json_response({"ok":ok})
        except ValueError as e:
            return fail(e)

    async def api_relay(self):
        if not self.ready():
            return fail("插件未就绪",503)
        rows = await self.engine.store.call("relay_history",100)
        cfg = self.engine.config.snapshot()
        for row in rows:
            if ref := group_ref(row["target_umo"]):
                names = group_names({**ref, "group_name": row["target_group_name"]}, cfg)
                row["target_display_name"] = names["group_display_name"] or row["alias"]
        return json_response({"items": rows})

    async def api_versions(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        return json_response(
            {
                "items": await self.engine.store.call(
                    "memory_versions", self.qint("id", 0, 0, 2**53 - 1)
                )
            }
        )

    async def api_save_memory(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        try:
            obj = await self.body()
            p = manual_proposal(obj, self.engine.config.snapshot()["memory"])
            identity = obj.get("id")
            if identity is not None and (type(identity) is not int or identity <= 0):
                raise ValueError("无效记忆ID")
            mid = await self.engine.store.call("manual_memory", p, identity)
            self.engine.log.emit("MEMORY", "manual_saved")
            return json_response({"ok": True, "id": mid})
        except sqlite3.IntegrityError:
            return fail("此会话存在相同人物/类型/主题的记忆，请编辑原记录")
        except ValueError as e:
            return fail(e)

    async def api_memory_action(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        try:
            obj = await self.body()
            mid = obj.get("id")
            action = obj.get("action")
            if type(mid) is not int or mid <= 0:
                raise ValueError("无效记忆ID")
            if action == "delete":
                if obj.get("confirm") is not True:
                    raise ValueError("删除需要明确确认")
                ok = await self.engine.store.call("delete_memory", mid)
            elif action in ("archive", "restore"):
                ok = await self.engine.store.call(
                    "archive_memory", mid, action == "restore"
                )
            else:
                raise ValueError("无效操作")
            if not ok:
                return fail("记录不存在，已过期，或置顶记录不能归档")
            self.engine.log.emit("MEMORY", str(action))
            return json_response({"ok": True})
        except ValueError as e:
            return fail(e)

    async def api_styles(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        rows = await self.engine.store.call(
            "list_styles",
            self.q("scope"),
            self.q("q"),
            self.q("status"),
            self.qint("offset", 0, 0, 1000000),
            self.qint("limit", 80, 1, 200),
        )
        return json_response({"items": rows,"actions":{k:v for k,v in self.engine.actions.items() if k=="style_flush"}})

    async def api_style_action(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        try:
            obj = await self.body()
            sid = obj.get("id")
            action = obj.get("action", "save")
            if (
                type(sid) is not int
                or sid <= 0
                or action not in ("save", "delete", "undo")
            ):
                raise ValueError("无效表达操作")
            if action == "delete" and obj.get("confirm") is not True:
                raise ValueError("删除需要确认")
            await self.engine.store.call("edit_style", sid, obj, action)
            self.engine.log.emit("LEARNING", "manual_" + action)
            return json_response({"ok": True})
        except sqlite3.IntegrityError:
            return fail("表达模式重复")
        except ValueError as e:
            return fail(e)

    async def api_usage(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        rows = await self.engine.store.call("usage_rows", self.qint("days", 15, 1, 90))
        rows=priced(rows,self.engine.config.snapshot(),getattr(self.engine.host,"usage_models",lambda:{})())
        _, budgets = await self.engine.gateway.usage_status()
        return json_response(
            {
                "items": rows,
                "today":day_key(),
                "timezone":self.engine.config.clock.status(),
                "budgets": budgets,
                "media": await self.engine.media.overview(self.qint("days", 15, 1, 90)),
                "private": await self.engine.store.call("private_usage_rows",day_key()),
                "note": "用量由 Provider 返回，缺失时自动估算。",
            }
        )

    async def api_logs(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        try:
            data=await asyncio.to_thread(
                    self.engine.log.list,
                    self.q("day"),
                    self.q("level"),
                    self.q("module"),
                    self.q("q"),
                    self.qint("limit", 300, 1, 2000),
                    self.qint("turn_id", 0, 0, 2**53 - 1),
                )
            return json_response({**data,"timezone":self.engine.config.clock.status(),
                "actions":{k:v for k,v in self.engine.actions.items() if k=="maintenance"}})
        except ValueError as e:
            return fail(e)

    async def api_action(self):
        if not self.ready():
            return fail("插件未就绪", 503)
        try:
            obj = await self.body()
            name = obj.get("name")
            scope = obj.get("scope") or None
            if scope and not await self.engine.store.call("get_session", scope):
                raise ValueError("会话不存在")
            accepted=self.engine.start_action(name,scope)
            action=self.engine.actions.get(name,{})
            if not accepted and action.get("state")!="running":
                return fail("当前操作未启用或不可执行")
            return json_response({"ok":True,"accepted":accepted,"action":action})
        except ValueError as e:
            return fail(e)

    async def api_action_status(self):
        if not self.ready():
            return fail("插件未就绪",503)
        name=self.q("name")
        ident=self.q("id")
        if ident:
            entry=self.engine.action_history.get(ident)
            return json_response(entry[1] if entry and entry[0]==name else {"state":"unknown"})
        action=self.engine.actions.get(name)
        if not action or ident and action.get("id")!=ident:
            return json_response({"state":"unknown"})
        return json_response(action)

    async def api_billing_test(self):
        if not self.ready():
            return fail("插件未就绪",503)
        try:
            obj=await self.body()
            result = await self.engine.balance.test_account(obj.get("account"))
            if result is None:
                return fail("已有余额查询任务，请稍后")
            return json_response({"ok":True,**result})
        except Exception as exc:
            return fail(public_reason(exc))
