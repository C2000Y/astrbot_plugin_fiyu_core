"""AstrBot 4.29.x integration. Framework-specific APIs live here."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlparse

import aiohttp
from astrbot.api.event import MessageChain
from astrbot.api.message_components import At, AtAll, File, Image, Plain, Poke, Record, Reply, Video
from astrbot.core.agent.message import (
    AssistantMessageSegment,
    TextPart,
    ThinkPart,
    ToolCallMessageSegment,
)
from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.exceptions import EmptyModelOutputError, ProviderNotFoundError
from astrbot.core.provider.entities import ToolCallsResult
from openai import APIConnectionError, APITimeoutError

from .core.embedding import EmbeddingProtocolError, EmbeddingProviderError, EmbeddingResult, ordered_vectors
from .core.media_policy import DASHSCOPE_MODEL_TYPES, native_origin, MIB
from .core.chat_history import LocalImage
from .core.local_media import checked_path, image_snapshot, local_path
from .core.media_input import bounded_io, checked_size, sniff
from .core.media_ingress import collect_media, component_sources, is_bot_mention
from .core.mentions import official_mentions
from .core.telemetry import BalanceCheckError, ModelFailure
from .core.avatars import verified_avatar
from .core.web_content import card_links, links_from_text
from .core.util import clean, contains_dsml, dump, ident, now, plain_reply_text, unsafe_secret


SEARCH_TOOLS = {
    "tavily": "web_search_tavily",
    "bocha": "web_search_bocha",
    "brave": "web_search_brave",
    "firecrawl": "web_search_firecrawl",
    "baidu_ai_search": "web_search_baidu",
    "exa": "web_search_exa",
    "anysearch": "web_search_anysearch",
    "deepseek": "web_search_deepseek",
    "serpapi": "web_search_serpapi",
}


class OneBotMedia:
    def __init__(self, original, cache):
        self.original = original
        self.cache = cache


class AstrHost:
    def __init__(self, context, root=None):
        self.context = context
        self.archive = Path(root) / "chat_media" if root else None

    async def chat_provider(self, umo):
        try:
            return await self.context.get_current_chat_provider_id(umo=umo)
        except ProviderNotFoundError:
            raise ModelFailure("provider_unavailable") from None

    def ai_enabled(self, event):
        return bool(
            self.context.get_config(umo=event.unified_msg_origin)
            .get("provider_settings", {})
            .get("enable", True)
        )

    async def persona(self, event, cfg):
        manager = self.context.persona_manager
        requested = cfg["persona"]["persona_id"]
        selected = None
        persona_id = requested
        try:
            if requested:
                selected = manager.get_persona_v3_by_id(requested)
            else:
                cm = self.context.conversation_manager
                cid = await cm.get_curr_conversation_id(event.unified_msg_origin)
                conv = (
                    await cm.get_conversation(event.unified_msg_origin, cid)
                    if cid
                    else None
                )
                persona_id, selected, _, _ = await manager.resolve_selected_persona(
                    umo=event.unified_msg_origin,
                    conversation_persona_id=getattr(conv, "persona_id", None),
                    platform_name=event.get_platform_name(),
                )
        except Exception:
            # Fail closed for persona scope: a transient resolver failure gets a separate fallback namespace.
            selected = None
            persona_id = "error:" + (requested or "session")
        if selected:
            examples = []
            for x in selected.get("_begin_dialogs_processed", [])[:16]:
                if x.get("role") in ("user", "assistant") and isinstance(
                    x.get("content"), str
                ):
                    examples.append({"role": x["role"], "content": x["content"][:1600]})
            if examples and len(examples) % 2:
                examples.pop()
            return {
                "id": str(persona_id or selected.get("name", "default")),
                "system": str(selected.get("prompt", ""))[:24000],
                "examples": examples,
            }
        return {
            "id": "fallback:" + str(persona_id or "default"),
            "system": cfg["persona"]["fallback_prompt"],
            "examples": [],
        }

    async def current_persona_id(self, umo, platform, cfg):
        """Admin display only; failures are unknown, not historical guesses."""
        manager=self.context.persona_manager
        requested=cfg["persona"]["persona_id"]
        if requested:
            return str(requested) if manager.get_persona_v3_by_id(requested) else "fallback:"+requested
        cm=self.context.conversation_manager
        cid=await cm.get_curr_conversation_id(umo)
        conv=await cm.get_conversation(umo,cid) if cid else None
        ident,selected,_,_=await manager.resolve_selected_persona(
            umo=umo,conversation_persona_id=getattr(conv,"persona_id",None),platform_name=platform)
        return str(ident or selected.get("name","default")) if selected else "fallback:"+str(ident or "default")

    def info(self, event):
        msgs = list(event.get_messages() or [])
        raw = getattr(event.message_obj, "raw_message", None)
        platform = str(event.get_platform_name())
        uid = str(event.get_sender_id() or "")
        selfid = str(event.get_self_id() or "")
        group = str(event.get_group_id() or "")
        if (
            platform == "aiocqhttp"
            and isinstance(raw, dict)
            and raw.get("group_id")
            and not group
        ):
            group = str(raw["group_id"])
        private = event.is_private_chat() and not group
        if not group and not private:
            return None
        # QQ official message payloads do not always carry a group name.
        # Prefer an actual adapter-supplied name, never infer one from prose.
        group_name = ""
        if group:
            nested = raw.get("group") if isinstance(raw, dict) else None
            supplied = (raw.get("group_name") if isinstance(raw, dict) else None,
                        nested.get("name") if isinstance(nested, dict) else None,
                        nested.get("group_name") if isinstance(nested, dict) else None,
                        getattr(event.message_obj, "group_name", None),
                        getattr(raw, "group_name", None))
            group_name = next((clean(name, 80).strip() for name in supplied
                               if isinstance(name, str) and name.strip() and name.strip() != group), "")
        poke = False
        other_poke = False
        if (
            isinstance(raw, dict)
            and platform == "aiocqhttp"
            and raw.get("post_type") == "notice"
            and raw.get("notice_type") == "notify"
            and raw.get("sub_type") == "poke"
        ):
            uid = str(raw.get("user_id") or uid)
            target = str(raw.get("target_id") or "")
            poke = bool(target and target == str(raw.get("self_id") or selfid))
            other_poke = not poke
        for message in msgs:
            if isinstance(message, Poke):
                target = message.target_id()
                if target and selfid and target == selfid:
                    poke = True
                elif target:
                    other_poke = True
        at = any(
            isinstance(m, At) and not isinstance(m, AtAll) and is_bot_mention(platform, m.qq, selfid)
            for m in msgs
        )
        at_others = any(
            isinstance(m, AtAll) or isinstance(m, At) and not is_bot_mention(platform, m.qq, selfid)
            for m in msgs
        )
        quotes = [m for m in msgs if isinstance(m, Reply)]
        mentioned_uids = list(dict.fromkeys(str(m.qq) for m in msgs
            if isinstance(m, At) and not isinstance(m, AtAll) and m.qq and str(m.qq) != "all"
            and not is_bot_mention(platform, m.qq, selfid)))[:12]
        raw_at, raw_others, raw_all, raw_known = official_mentions(platform, raw, selfid)
        at = at or raw_at
        at_others = at_others or bool(raw_others) or raw_all
        mentioned_uids = list(dict.fromkeys([*mentioned_uids, *raw_others]))[:12]
        addressing = ("both" if at and at_others else "bot" if at else
                      "other" if at_others else "unknown" if platform in ("qq_official", "qq_official_webhook")
                      and not raw_known else "none")
        quoted_uids = list(dict.fromkeys(str(q.sender_id) for q in quotes
            if q.sender_id and str(q.sender_id) != selfid))[:12]
        quote_bot = any(m.sender_id and str(m.sender_id) == selfid for m in quotes)
        unverified_quotes = [
            clean(q.message_str or q.text, 1800) for q in quotes if not q.sender_id
        ]
        direct = (
            private
            or at
            or (quote_bot and not at_others)
            or (bool(getattr(event, "is_at_or_wake_command", False)) and not at_others)
        )
        original = "".join(m.text for m in msgs if isinstance(m, Plain)) or str(
            event.message_str or ""
        )
        text = str(event.message_str or "").strip()
        share_links = []
        for component in msgs[:24]:
            if isinstance(component, Plain):
                share_links.extend(links_from_text(component.text))
            else:
                share_links.extend(card_links(component))
        if not msgs:
            share_links.extend(links_from_text(original))
        share_links = list(dict.fromkeys(share_links))[:8]
        if share_links and not text:
            text = "[分享链接]"
        for q in quotes[:2]:
            qt = clean(getattr(q, "message_str", None) or getattr(q, "text", None), 500)
            if qt:
                text += f"\n[引用消息：{clean(q.sender_nickname, 50) or '群友'}：{qt}]"
        if at_others:
            text += " [提及群友或全体成员]"
        images = [m for m in msgs if isinstance(m, Image)]
        image_senders = [uid] * len(images)
        # QQ may expose quoted images as Reply.chain; use only real adapter components.
        for q in quotes[:2]:
            quoted_images = [m for m in (q.chain or []) if isinstance(m, Image)]
            images.extend(quoted_images)
            image_senders.extend([str(q.sender_id or uid)] * len(quoted_images))
        if images:
            text += f" [图片×{min(len(images), 20)}]"
        media = collect_media(msgs, raw, platform, record_type=Record, video_type=Video, file_type=File)
        if platform == "aiocqhttp" and (images or media):
            import os
            cache = local_path(os.environ.get("FIYU_ONEBOT_MEDIA_DIR"))
            if cache:
                images = [OneBotMedia(item, cache) for item in images]
                media = [(kind, OneBotMedia(item, cache)) for kind, item in media]
        for kind, _ in media:
            text += " [语音]" if kind == "audio" else " [视频]"
        if poke:
            text = "[戳了一下肥鱼]"
        ext_id = str(getattr(event.message_obj, "message_id", "") or "")
        if not ext_id:
            ext_id = "event-" + ident(
                str(getattr(event, "created_at", now())) + uid + text, 24
            )
        sender=getattr(event.message_obj,"sender",None)
        supplied=[getattr(sender,"avatar_url",None),getattr(sender,"avatar",None)]
        if isinstance(raw,dict):
            for obj in (raw.get("sender"),raw.get("author")):
                if isinstance(obj,dict):
                    supplied.extend((obj.get("avatar_url"),obj.get("avatar")))
        avatar=next((url for candidate in supplied if (url:=verified_avatar(platform,candidate))),"")
        return {
            "platform": platform,
            "platform_id": str(event.get_platform_id()),
            "group": group,
            "group_name": group_name,
            "kind": "private" if private else "group",
            "location": uid if private else group,
            "umo": str(event.unified_msg_origin),
            "uid": uid,
            "name": str(event.get_sender_name() or ""),
            "avatar_url":avatar,
            "self_message": bool(uid and selfid and uid == selfid),
            "ext_id": ext_id,
            "text": text.strip(),
            "original": original.strip(),
            "web_links": share_links,
            "directed": direct,
            "direct_reason": "poke"
            if poke
            else "private"
            if private
            else "at"
            if at
            else "quote"
            if quote_bot
            else "wake",
            "poke": poke,
            "other_poke": other_poke,
            "at_others": at_others,
            "mention_target": addressing,
            "mention_verified": bool(at or at_others or raw_known or platform not in ("qq_official", "qq_official_webhook")),
            "mentioned_uids": mentioned_uids,
            "quoted_uids": quoted_uids,
            "images": images[:20],
            "image_senders": image_senders[:20],
            "media": media,
            "media_components": [type(m).__name__ for m in msgs[:24]],
            "unverified_quotes": unverified_quotes,
        }

    @staticmethod
    def is_command(event, info, prefixes):
        if any(info["original"].startswith(p) for p in prefixes if p):
            return True
        # Let real registered commands (including custom prefixes) pass to AstrBot.
        handlers = event.get_extra("activated_handlers", []) or []
        for h in handlers:
            if any(
                type(f).__name__
                in ("CommandFilter", "CommandGroupFilter", "RegexFilter")
                for f in getattr(h, "event_filters", [])
            ):
                return True
        return False

    @staticmethod
    def consume(event):
        event.should_call_llm(True)
        event.stop_event()

    async def generate(
        self,
        provider,
        prompt,
        system,
        *,
        tools=None,
        contexts=None,
        tool_results=None,
        images=None,
        force_tool=False,
    ):
        schemas = (
            ToolSet(
                [
                    FunctionTool(
                        name=t["name"],
                        description=t["description"],
                        parameters=t["parameters"],
                    )
                    for t in tools
                ]
            )
            if tools
            else None
        )
        # Reduce hidden network retries where the native provider supports this option.
        kwargs = {"request_max_retries": 1}
        if force_tool and schemas and self._supports_forced_tool(provider):
            kwargs["tool_choice"] = "required"
        if tool_results:
            kwargs["tool_calls_result"] = tool_results
        try:
            return await self.context.llm_generate(
                chat_provider_id=provider,
                prompt=prompt,
                system_prompt=system,
                contexts=contexts or [],
                image_urls=images or [],
                tools=schemas,
                **kwargs,
            )
        except APITimeoutError:
            raise ModelFailure("timeout") from None
        except (ProviderNotFoundError, APIConnectionError):
            raise ModelFailure("provider_unavailable") from None
        except EmptyModelOutputError:
            raise ModelFailure("invalid_response") from None

    def _supports_forced_tool(self, provider_id):
        # AstrBot 4.29 OpenAI source forwards tool_choice. Do not assume every
        # compatible model or thinking-mode configuration implements it.
        try:
            p = self.context.get_provider_by_id(provider_id)
            base = str(p.provider_config.get("api_base", "") or p.client.base_url)
            return urlparse(base).hostname == "api.deepseek.com"
        except (AttributeError, TypeError, ValueError):
            return False

    @staticmethod
    def tool_result(response, results: list[tuple[str, str]]):
        # Use the same message model as AstrBot's native runner; preserve DeepSeek reasoning within this turn only.
        parts = []
        if getattr(response, "reasoning_content", None) is not None or getattr(
            response, "reasoning_signature", None
        ):
            parts.append(
                ThinkPart(
                    think=response.reasoning_content or "",
                    encrypted=getattr(response, "reasoning_signature", None),
                )
            )
        if response.completion_text and not contains_dsml(response.completion_text):
            parts.append(TextPart(text=response.completion_text))
        return ToolCallsResult(
            tool_calls_info=AssistantMessageSegment(
                content=parts or None, tool_calls=response.to_openai_tool_calls_model()
            ),
            tool_calls_result=[
                ToolCallMessageSegment(tool_call_id=i, content=[TextPart(text=s)])
                for i, s in results
            ],
        )

    async def embed(self, pid, texts):
        if not texts:
            return []
        p = self.context.get_provider_by_id(pid)
        if not p or not hasattr(p, "get_embeddings"):
            raise ModelFailure("provider_unavailable")
        try:
            adapter = self._embedding_adapter(p)
            if adapter == "openai":
                # Reuse the initialized provider client and request settings. Its public
                # list-only helper discards indices and uses SDK retries by default.
                response = await p.client.with_options(max_retries=0).embeddings.create(
                    input=texts, model=p.model, **p._embedding_kwargs()
                )
                rows = getattr(response, "data", None)
                if not isinstance(rows, list):
                    raise EmbeddingProtocolError("Embedding 响应缺少向量列表")
                vectors = ordered_vectors(
                    ((getattr(row, "index", None), getattr(row, "embedding", None)) for row in rows), len(texts)
                )
                usage = getattr(response, "usage", None)
                return EmbeddingResult(vectors, getattr(usage, "prompt_tokens", None))
            if adapter == "dashscope":
                return await self._dashscope_embedding(p, texts)
            return await p.get_embeddings(texts)
        except APITimeoutError:
            raise ModelFailure("timeout") from None
        except (ProviderNotFoundError, APIConnectionError):
            raise ModelFailure("provider_unavailable") from None

    @staticmethod
    def _embedding_adapter(provider):
        cls = type(provider)
        if cls.__module__ == "astrbot.core.provider.sources.openai_embedding_source" and cls.__name__ == "OpenAIEmbeddingProvider":
            return "openai"
        if cls.__module__ == "astrbot.core.provider.sources.dashscope_embedding_source" and cls.__name__ == "DashScopeEmbeddingProvider":
            return "dashscope"
        return "native"

    @staticmethod
    def _dashscope_multimodal(model):
        return "vl-embedding" in model or model.startswith(("multimodal-embedding", "tongyi-embedding-vision"))

    async def _dashscope_embedding(self, provider, texts):
        from dashscope import MultiModalEmbedding, TextEmbedding

        multimodal = self._dashscope_multimodal(provider.model)
        sdk = MultiModalEmbedding if multimodal else TextEmbedding
        options = {"base_address": provider.base_url, "headers": provider.request_headers.copy()}
        dimension = provider.get_dim()
        if dimension > 0:
            options["dimension"] = dimension
        # Keep the synchronous SDK's network timeout bounded even if the coroutine is cancelled.
        timeout = provider.provider_config.get("timeout", 20)
        options["request_timeout"] = max(1, min(120, int(timeout))) if str(timeout).isdigit() else 20
        response = await asyncio.to_thread(
            sdk.call, model=provider.model, api_key=provider.api_key,
            input=[{"text": text} for text in texts] if multimodal else texts, **options,
        )
        status = getattr(response, "status_code", None)
        if status != 200:
            raise EmbeddingProviderError(status, getattr(response, "code", None))
        output = getattr(response, "output", None)
        rows = output.get("embeddings") if isinstance(output, Mapping) else None
        if not isinstance(rows, list):
            raise EmbeddingProtocolError("Embedding 响应缺少向量列表")
        indexed = []
        for row in rows:
            if not isinstance(row, Mapping):
                raise EmbeddingProtocolError("Embedding 响应条目异常")
            index = row.get("text_index", row.get("index"))
            if "index" in row and row["index"] != index:
                raise EmbeddingProtocolError("Embedding 响应位置冲突")
            indexed.append((index, row.get("embedding")))
        usage = getattr(response, "usage", None)
        tokens = usage.get("total_tokens") if isinstance(usage, Mapping) else None
        return EmbeddingResult(ordered_vectors(indexed, len(texts)), tokens)

    def embedding_fingerprint(self, pid):
        info = self.embedding_metadata(pid)
        return info["identity"] if info else ""

    def embedding_metadata(self, pid):
        if not pid:
            return None
        p = self.context.get_provider_by_id(pid)
        if not p or not hasattr(p, "get_embeddings"):
            return None
        cfg = getattr(p, "provider_config", {})
        model = str(getattr(p, "model", "") or p.get_model() or cfg.get("embedding_model", ""))
        adapter = self._embedding_adapter(p)
        endpoint = str(cfg.get("embedding_api_base", cfg.get("api_base", "")))
        dimension, input_format = 0, "texts"
        if adapter == "openai":
            endpoint = str(p.client.base_url)
            dimension = p._embedding_kwargs().get("dimensions", 0)
        elif adapter == "dashscope":
            endpoint = str(p.base_url)
            dimension = p.get_dim()
            if self._dashscope_multimodal(model):
                input_format = "text_objects"
        dimension = dimension if type(dimension) is int and 1 <= dimension <= 8192 else 0
        return {
            "identity": ident(dump([pid, adapter, type(p).__qualname__, model, endpoint, dimension]), 32),
            "model": model, "dimension": dimension, "input_format": input_format,
        }

    async def kb(self, name, query, top_k):
        manager = self.context.kb_manager
        helper = await manager.get_kb_by_name(name)
        if not helper or getattr(helper, "init_error", None):
            return {"error": "知识库不存在或未初始化"}
        result = await manager.retrieve(
            query=query,
            kb_names=[name],
            top_k_fusion=max(20, top_k * 3),
            top_m_final=top_k,
        )
        if not result or not result.get("results"):
            return {"results": [], "message": "未检索到相关资料，可调整查询词后重试。"}
        return {
            "results": [
                {
                    "source": x.get("doc_name", ""),
                    "content": str(x.get("content", ""))[:1800],
                    "chunk": x.get("chunk_index"),
                }
                for x in result["results"]
            ]
        }

    def web_credentials(self, umo=None):
        """Reuse configured credentials for this actual AstrBot profile.

        The values remain internal to the service adapter; the Dashboard
        receives only configured/source flags, never these keys.
        """
        p = self.context.get_config(umo=umo).get("provider_settings", {})
        return {
            "tavily": p.get("websearch_tavily_key", []),
            "firecrawl": p.get("websearch_firecrawl_key", []),
            "exa": p.get("websearch_exa_key", []),
            "baidu": p.get("websearch_baidu_app_builder_key", ""),
        }

    def web_legacy_provider(self, umo=None):
        p = self.context.get_config(umo=umo).get("provider_settings", {})
        selected=p.get("websearch_provider")
        return selected if p.get("web_search") and selected in SEARCH_TOOLS and selected not in (
            "tavily","firecrawl","exa","baidu_ai_search") else ""

    async def web_search(self, event, query):
        from astrbot.core.astr_agent_context import (
            AgentContextWrapper,
            AstrAgentContext,
        )
        from astrbot.core.tools.registry import get_builtin_tool_class

        p = self.context.get_config(umo=event.unified_msg_origin).get(
            "provider_settings", {}
        )
        if not p.get("web_search") or p.get("websearch_provider") not in SEARCH_TOOLS:
            return {"error": "请在该会话的 AstrBot 配置文件中启用并配置原生网页搜索。"}
        if unsafe_secret(query):
            return {"error": "搜索词包含敏感标识，请仅查询公开信息。"}
        cls = get_builtin_tool_class(SEARCH_TOOLS[p["websearch_provider"]])
        if not cls:
            return {"error": "该搜索服务未加载"}
        context = AgentContextWrapper(
            context=AstrAgentContext(context=self.context, event=event)
        )
        if p["websearch_provider"] == "deepseek":
            query = query[:128]
        result = await cls().call(context, query=query)
        if isinstance(result, str):
            return result
        return (
            "\n".join(
                str(getattr(x, "text", "")) for x in getattr(result, "content", [])
            )
            or "没有搜索结果"
        )

    def media_roots(self, component):
        from astrbot.core.utils.astrbot_path import get_astrbot_temp_path

        if isinstance(component, LocalImage):
            return (self.archive,) if self.archive else ()
        roots = (Path(get_astrbot_temp_path()),)
        if isinstance(component, OneBotMedia):
            return (*roots, component.cache)
        return roots

    async def image_file(self, component):
        roots = self.media_roots(component)
        raw = component.original if isinstance(component, OneBotMedia) else component
        value = (raw.path if isinstance(raw, LocalImage)
                 else getattr(raw, "url", "") or getattr(raw, "file", ""))
        if isinstance(value, str) and value.startswith(("https://", "http://", "base64://", "data:image/")):
            # Only the SDK materializes remote/inline images. Recheck its output.
            value = await raw.convert_to_file_path()
        path = local_path(str(value))
        if not path:
            raise ModelFailure("media_source_unavailable")
        return await bounded_io(image_snapshot, path, roots)

    @staticmethod
    def media_sources(component):
        return component_sources(component.original if isinstance(component, OneBotMedia) else component)

    @staticmethod
    async def decode_silk(path, output):
        # Reuse the host's decoder only on the input already downloaded and
        # bounded by Fiyu. It has no network activity. The SDK decoder is
        # synchronous internally; keep it off the chat event loop.
        def decode():
            from astrbot.core.utils.tencent_record_helper import tencent_silk_to_wav
            return asyncio.run(tencent_silk_to_wav(str(path), str(output)))

        work = asyncio.create_task(asyncio.to_thread(decode))
        try:
            await asyncio.shield(work)
        except asyncio.CancelledError:
            # Keep the temporary directory alive until the bounded decode ends.
            await asyncio.gather(work, return_exceptions=True)
            raise
        except ImportError:
            raise ModelFailure("media_converter_missing") from None
        except Exception:
            raise ModelFailure("media_conversion_failed") from None

    async def media_file(self, component):
        # Compatibility accessor for an already materialized host file.
        # Actual remote inputs go through the bounded preparation module.
        for value in self.media_sources(component):
            if path := local_path(value):
                try:
                    path = await bounded_io(checked_path, path, self.media_roots(component))
                    checked_size(path, 300 * MIB)
                    await bounded_io(sniff, path)
                    return str(path)
                except (ValueError, OSError):
                    continue
        raise ModelFailure("media_source_unavailable")

    async def synthesize(self, provider_id, text):
        provider = self.context.get_provider_by_id(provider_id)
        if not provider or not callable(getattr(provider, "get_audio", None)):
            raise ModelFailure("provider_unavailable")
        return await provider.get_audio(text)

    async def transcribe(self, provider_id, path):
        provider = self.context.get_provider_by_id(provider_id)
        if not provider or not callable(getattr(provider, "get_text", None)):
            raise ModelFailure("provider_unavailable")
        return await provider.get_text(path)

    @staticmethod
    def _native_provider_origin(provider):
        cfg = getattr(provider, "provider_config", {})
        raw = cfg.get("api_base", "") if isinstance(cfg, Mapping) else ""
        if not raw:
            raw = getattr(getattr(provider, "client", None), "base_url", "")
        return native_origin(raw)

    def media_provider_catalog(self):
        """Metadata only. The key is obtained from the selected provider on demand."""
        result = []
        for provider in self.context.get_all_providers():
            try:
                result.append({"id": str(provider.meta().id), "model": str(provider.get_model()),
                               "origin": self._native_provider_origin(provider)})
            except (AttributeError, TypeError, ValueError):
                continue
        return result

    def media_provider_key(self, provider_id):
        provider = self.context.get_provider_by_id(provider_id)
        if not provider or not self._native_provider_origin(provider):
            raise ModelFailure("provider_endpoint_invalid")
        keys = provider.get_keys()
        if not isinstance(keys, (list, tuple)):
            return ""
        return next((key for key in keys if isinstance(key, str) and key.strip()), "")

    def has_media_provider(self, kind, provider_id):
        provider = self.context.get_provider_by_id(provider_id)
        method = {"stt": "get_text", "tts": "get_audio"}.get(kind, "")
        return bool(provider and method and callable(getattr(provider, method, None)))

    @staticmethod
    def media_supported(event, kind):
        platform = event.get_platform_name()
        return (platform == "weixin_oc" and kind == "image") or kind in ("image", "audio") and platform in {
            "aiocqhttp", "qq_official", "qq_official_webhook"
        }

    @staticmethod
    async def send_media(event, kind, path):
        if not AstrHost.media_supported(event, kind):
            return False
        component = Image.fromFileSystem(path) if kind == "image" else Record.fromFileSystem(path)
        await event.send(MessageChain([component]))
        return True

    @staticmethod
    async def send(event, text):
        # Only plain text from the model. Never interpret model-generated @/CQ syntax as commands.
        text = plain_reply_text(text)
        if not text:
            return False
        await event.send(MessageChain().message(text))
        # Adapter's event.send has no uniform delivery receipt; no claim of client delivery.
        return True

    async def notify(self, umo, text, mention=""):
        chain = MessageChain()
        if mention:
            chain.chain.append(At(qq=mention))
        chain.message(text)
        return await self.context.send_message(umo, chain)

    async def balance_account(self, account):
        from .core.billing import request_balance
        p=self.context.get_provider_by_id(account["provider"]) if account["provider"] else None
        if account["auth"]=="provider" and (not p or not hasattr(p,"get_keys")):
            raise BalanceCheckError("provider")
        base=str(getattr(p,"provider_config",{}).get("api_base") or "") if p else ""
        keys=p.get_keys() if p and account["auth"]=="provider" else ()
        return await request_balance(account,base,keys[0] if keys else "")

    async def balance(self, pid, currency, timeout=20):
        # Compatibility adapter; use the same bounded, non-redirecting client
        # as the current configurable balance accounts.
        from .core.billing import request_balance
        p = self.context.get_provider_by_id(pid)
        if not p or not hasattr(p, "get_keys"):
            raise BalanceCheckError("provider")
        keys = p.get_keys()
        account={"id":"legacy-deepseek","name":"DeepSeek","provider":pid,
                 "parser":"deepseek","endpoint":"/user/balance","unit":currency}
        base=str(getattr(p,"provider_config",{}).get("api_base") or "")
        return await request_balance(account,base,keys[0] if keys else "",timeout)

    def sticker_persona(self,ident,cfg):
        if ident.startswith("fallback:"):
            return cfg["persona"]["fallback_prompt"]
        try:
            selected=self.context.persona_manager.get_persona_v3_by_id(ident)
            if selected:
                return str(selected.get("prompt",""))[:24000]
        except Exception:
            pass
        return ident

    def usage_models(self):
        result={}
        for method in ("get_all_providers","get_all_embedding_providers","get_all_tts_providers","get_all_stt_providers"):
            try:
                for p in getattr(self.context,method)():
                    ident=str(p.meta().id)
                    result[ident]=ident+" · "+str(p.get_model())
            except Exception:
                continue
        return result

    async def options(self):
        def providers(items):
            return [
                {"id": str(p.meta().id), "label": f"{p.meta().id} · {p.get_model()}"}
                for p in items
            ]

        chat = providers(self.context.get_all_providers())
        embedding = providers(self.context.get_all_embedding_providers())
        try:
            kbs = [
                {
                    "id": str(k.kb_id),
                    "name": str(k.kb_name),
                    "description": str(k.description or ""),
                }
                for k in await self.context.kb_manager.list_kbs()
            ]
        except Exception:
            kbs = []
        try:
            personas = [
                {"id": str(p.persona_id), "label": str(p.persona_id)}
                for p in await self.context.persona_manager.get_all_personas()
            ]
        except Exception:
            personas = []
        native = [p for p in self.media_provider_catalog() if p["origin"]]
        def direct_options(kind):
            return [{"id": p["id"], "label": f"{p['id']} · {p['model']}"}
                    for p in native if p["model"] in DASHSCOPE_MODEL_TYPES[kind]]

        stt = providers(self.context.get_all_stt_providers()) if hasattr(self.context, "get_all_stt_providers") else []
        return {
            "chat_provider": chat,
            "embedding_provider": embedding,
            "tts_provider": providers(self.context.get_all_tts_providers())
                if hasattr(self.context, "get_all_tts_providers") else [],
            "stt_provider": stt + [p for p in direct_options("stt") if p["id"] not in {x["id"] for x in stt}],
            "stt_host_provider": stt,
            "stt_native_provider": direct_options("stt"),
            "image_provider": direct_options("image"),
            "omni_provider": direct_options("omni"),
            "media_credential_provider": [{"id": p["id"], "label": f"{p['id']} · {p['origin']}"}
                                          for p in native],
            "persona": personas,
            "knowledge_bases": kbs,
        }
