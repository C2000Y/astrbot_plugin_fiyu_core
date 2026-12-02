"""Declarative media capabilities for the native function-call registry.

The recognizer is a cheap routing/side-effect guard, not a command language.
The chat model interprets the request, chooses the tool and supplies its
creative prompt, speech or question. A bare request has no spend authority.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .attachments import expected_reference_count, has_multi_reference_hint
from .conversation_media import explicit_request, request_text, VOICE_REQUEST
from .media import media_permission
from .media_policy import MAX_UNITS, MEDIA_LABELS, configured_allowance
from .interaction import safe_ack
from .tool_contracts import DeferredAction
from .util import contains_dsml, day_key, unsafe_secret


@dataclass(frozen=True)
class MediaDefinition:
    kind: str
    operation: str
    long_running: bool
    description: str
    properties: dict
    required: tuple

    def spec(self, name):
        return {
            "name": name, "group": "media", "group_label": "绘图、语音与音视频",
            "routing_hint": MEDIA_HINT.pattern,
            "description": self.description,
            "parameters": {"type": "object", "properties": self.properties,
                           "required": list(self.required), "additionalProperties": False},
        }

    def feedback(self, args, *, inputs_ready=False):
        """Describe the actual planned operation, without provider internals."""
        task = {"capability": self.kind, "operation": self.operation,
                "inputs_ready": bool(inputs_ready)}
        for key in ("prompt", "question", "text"):
            value = args.get(key)
            if isinstance(value, str) and not contains_dsml(value) and not unsafe_secret(value):
                task["request"] = value.strip()[:400]
                break
        if self.kind == "image":
            count = args.get("count", 1)
            if type(count) is int and 1 <= count <= MAX_UNITS["image"]:
                task["count"] = count
        if args.get("media_type") in ("auto", "audio", "video"):
            task["media_type"] = args["media_type"]
        return task


def text_arg(description, maximum=1000, minimum=1):
    return {"type": "string", "description": description, "minLength": minimum, "maxLength": maximum}


ACK = text_arg("根据本工具的实际完整任务内容，用人格说一句简短开始陈述。插件仅在原图/内容/权限及额度检查通过后发送；不再追问、不索要素材、不表示已经完成。需要澄清时不要提交该工具。", 100, 0)
ASSET_ID = {"type": "string", "minLength": 2, "maxLength": 40, "description": "recent_assets 中的真实素材编号，例如 img-518-1 或 vid-520-1"}
REFERENCE_IDS = {
    "type": "array", "items": ASSET_ID, "minItems": 1, "maxItems": 4, "uniqueItems": True,
    "description": "按使用顺序指定本人上传或本条引用的参考图编号（如先动作参考、后角色参考）。省略时按近期素材顺序选择。",
}
DRAW = {
    "prompt": text_arg("可实际生成的具体画面提示词。依据本人明确需求；只在本人授权自由发挥时由你决定主题。"),
    "count": {"type": "integer", "minimum": 1, "maximum": MAX_UNITS["image"],
              "description": "图片张数，默认一张。"},
    "ack": ACK,
}
EDIT = {
    **DRAW,
    "reference_ids": REFERENCE_IDS,
}
DEFINITIONS = {
    "generate_image": MediaDefinition("image", "draw", True,
        "根据用户明确绘图请求生成图片。需求没有主题且未授权自由发挥时先自然追问，不调用本工具。"
        "仅询问是否会画图不执行。自行组织具体提示词和开始回应。", DRAW, ("prompt",)),
    "edit_image": MediaDefinition("image", "edit", True,
        "依据明确要求编辑当前会话同一用户最近上传或引用的授权图片；支持多图按顺序传入 reference_ids（如动作参考、角色参考）。缺少修改要求/原图时先询问。不能传 URL、路径或其他群的图，绝不私自转为纯文生图。",
        EDIT, ("prompt",)),
    "transcribe_audio": MediaDefinition("stt", "caption", False,
        "将当前请求者近期实际收到的语音转换为文字。",
        {"asset_id": ASSET_ID}, ()),
    "analyze_media": MediaDefinition("omni", "caption", True,
        "分析当前请求者实际收到的近期音频或视频，依据明确问题或用户授权的概述。不能读取任意链接。",
        {"question": text_arg("针对实际音视频的问题", 400), "media_type": {
            "type":"string", "enum":["auto","audio","video"], "description":"实际媒体类型"},
         "asset_id": ASSET_ID,
         "detail": {"type": "string", "enum": ["observe", "report"],
                    "description": "observe=作为观察供聊天自然接话；report=用户明确要求详细分析报告"},
         "ack": ACK}, ("question",)),
    "speak": MediaDefinition("tts", "speak", False,
        "用户明确要求语音回复时，将你按人格组织好的实际回复合成为语音。",
        {"text": text_arg("最终要说的正文，不含代码块或工具标记", MAX_UNITS["tts"])}, ("text",)),
}

MEDIA_HINT = re.compile(r"画图|画画|画(?:个|只|一|张|幅|一下)|绘图|绘制|(?:生成|做|设计).*?(?:图像|图片|头像|图)|改图|修图|(?:修改|编辑).*?(?:图|照片)|语音|音频|视频|转写|转录|转文字|朗读|念给|说给.*听", re.I)
IMAGE_HINT = re.compile(r"画图|绘图|画画|绘制|画(?:个|只|一|张|幅|一下)|^(?:(?:你|请|帮我|给我|麻烦|能不能|可以|来))*画|改图|修图|(?:生成|做|设计|编辑|修改|改|修).*?(?:图|头像|照片)", re.I)
REFERENCE_HINT = re.compile(r"参考图|参考(?:这|上|前|刚才|我发|原|图)|参照|照着(?:这|图|原)|以.{0,24}(?:图|照片).{0,12}(?:参考|为准)|保留.{0,16}(?:角色|人物|外貌|原图)")
WAIT_ATTACHMENT = re.compile(r"(?:等我|一会儿?|稍后|待会儿?|等下|我先|先发|先上传)(?:(?!给我|等你).){0,24}(?:发|上传|给你).{0,20}(?:图|照片|素材|参考)|(?:先发|先上传).{0,20}(?:图|照片|素材)|(?:发|上传).{0,20}(?:图|照片|素材).{0,12}(?:后|之后)")
EDIT_HINT = re.compile(r"改图|修图|(?:编辑|修改|改|处理).*?(?:图|照片)|把.{0,16}(?:图|照片).{0,20}(?:改|换|变|调|去掉|加上)")
CAPABILITY_QUESTION = re.compile(r"^(?:你)?(?:会不会|会|支持|有没有|有|能不能|能|可以)(?:画图|绘图|画画|绘画|图像生成|语音回复|语音识别|语音转文字|转文字|视频理解)(?:工具|功能)?[吗嘛呢？?！!。]*$|(?:画图|绘图|画画|语音|转文字).{0,12}(?:贵吗|收费吗|收费的|多少钱|支持吗|用什么模型|怎么配置|什么功能)")
FREE_CREATIVE = re.compile(r"随便|自由发挥|你(?:自己)?想画|你喜欢|你决定|你来选|自己选")
BARE_DRAW = re.compile(r"^(?:(?:请|麻烦|拜托|帮我|给我|你|能不能|可不可以|可以|想|来|试着|赶紧|现在|一下))*"
                       r"(?:画(?:一?(?:张|幅|个|副))?(?:图|画|图片)?|绘图|绘画|生成(?:一张)?图片|来(?:一张|张)图)"
                       r"(?:(?:一下|试试|吧|吗|嘛|呗|啦|啊|可以吗|谢谢))*[。！!？?，,、:：]*$")
BARE_EDIT = re.compile(r"^(?:(?:你|请|帮我|麻烦|给我|可以|能不能))*"
                       r"(?:改|修|编辑|修改)(?:一下|个|一张|这张)?(?:图片|图|照片)"
                       r"(?:吧|呗|吗|嘛|一下)*[。！!？?，,、:：]*$")
CANCEL_MEDIA = re.compile(r"^(?:先别发|先别说|先别画|别画了|不用画了|不画了|取消(?:画图|绘图|生成|任务)?|算了|停一下|停止|不用回答了)[。！!？?，,~～\s]*$")
# A conservative completeness hint for the bounded tool-omission recovery,
# not a requirement for normal semantic planning. Mere discussion of drawing
# must not be turned into a paid output.
CLEAR_IMAGE_REQUEST = re.compile(r"^(?:(?:你)?(?:请|帮我|给我|麻烦|拜托|能不能|可不可以|可以|试着)(?:你)?)+(?:画|绘制|生成|改图|修图|编辑|修改)|^(?:画(?:一?(?:只|张|幅|个|副))|绘制|把.{0,16}(?:图片|图|照片).{0,16}(?:改|换|变|调|去掉|加上))")


@dataclass(frozen=True)
class MediaIntent:
    kind: str = ""
    needs_details: bool = False
    inquiry: bool = False
    creative: bool = False
    followup: bool = False
    operation: str = ""
    awaiting: str = ""
    confirmed: bool = False
    expected_count: int = 1
    multi_ref: bool = False


def media_intent(info, cfg, pending="", pending_operation=""):
    text = request_text(info, cfg)
    compact = re.sub(r"\s+", "", text)
    if CAPABILITY_QUESTION.search(compact):
        return MediaIntent(inquiry=True)
    if CANCEL_MEDIA.fullmatch(compact):
        return MediaIntent()
    fixed = explicit_request(info, cfg)
    if fixed and fixed[0] in ("stt", "omni"):
        return MediaIntent(fixed[0])
    if VOICE_REQUEST.match(text) or re.search(r"(?:用|发|来|改成).{0,10}语音|语音.{0,8}(?:说|回复|回答)|朗读|念给", text):
        return MediaIntent("tts")
    if re.search(r"转文字|转写|转录|语音.{0,10}文字", text) and (
            not re.search(r"图|照片|截图", text) or re.search(r"语音|录音|音频", text)):
        return MediaIntent("stt")
    if re.search(r"(?:分析|理解|听|看看|讲讲).{0,16}(?:音频|视频|语音|录音)|(?:音频|视频|录音).{0,14}(?:说了|讲了|内容|是什么)", text):
        return MediaIntent("omni")
    if (IMAGE_HINT.search(text) or EDIT_HINT.search(text)
            or (REFERENCE_HINT.search(text) and WAIT_ATTACHMENT.search(text))
            or fixed and fixed[0] == "image"):
        free = bool(FREE_CREATIVE.search(text))
        # For the explicit fast path test the actual content, not the command prefix.
        body = fixed[1] if fixed and fixed[0] == "image" else text
        edit = bool(fixed and fixed[2] or EDIT_HINT.search(text) or REFERENCE_HINT.search(text))
        bare = not free and bool((BARE_EDIT if edit else BARE_DRAW).fullmatch(re.sub(r"\s+", "", body)))
        wait = "reference" if edit and WAIT_ATTACHMENT.search(text) else ""
        exp_count = expected_reference_count(text) if edit else 1
        multi = edit and (exp_count > 1 or has_multi_reference_hint(text))
        confirmed=bool(not bare and not wait and CLEAR_IMAGE_REQUEST.search(compact)
                       and not re.search(r"多久|多少钱|需要多少|贵不贵|收费|教程|步骤",compact))
        return MediaIntent("image", bare, creative=free, operation="edit" if edit else "draw", awaiting=wait,
                           confirmed=confirmed, expected_count=exp_count, multi_ref=multi)
    if (pending and len(compact) > 1
            and not re.fullmatch(r"(?:哈哈+|呵呵+|嗯+|哦+|好|好的|行|随便聊聊)[。！!？?]*", compact)
            and not re.search(r"[？?]$|(?:是什么|怎么样|多少|怎么回事|有何影响)[。！!]*$", compact)):
        return MediaIntent(pending, followup=True, operation=pending_operation or ("draw" if pending == "image" else ""))
    return MediaIntent()


def legacy_action(request):
    kind, prompt, edit, count = request
    if kind == "image":
        return DeferredAction("edit_image" if edit else "generate_image", {"prompt": prompt, "count": count})
    if kind == "stt":
        return DeferredAction("transcribe_audio", {})
    return DeferredAction("analyze_media", {"question": prompt[:400], "detail": "report"})


class MediaActions:
    def __init__(self, meter, credentials=None):
        self.meter = meter
        self.credentials = credentials

    def specs(self, meta, cfg):
        if not meta.get("solicited") or meta.get("media_inquiry"):
            return []
        wanted = meta.get("media_kind")
        loaded = [definition.spec(name) for name, definition in DEFINITIONS.items()
                if definition.kind == wanted
                and not meta.get("media_clarify") and not meta.get("media_waiting")
                and self.ready(wanted, meta, cfg)
                and (not meta.get("media_operation") or meta["media_operation"] == definition.operation)
                and self.inputs_ready(name, meta)]
        # Discovery is independent of a keyword hit. The planning tool does
        # not spend: it binds a request to the current human and checks inputs.
        selectable = [name for name, definition in DEFINITIONS.items()
                      if self.ready(definition.kind, meta, cfg)
                      and (definition.kind not in ("image","tts") or self.inputs_ready(
                          "generate_image" if definition.kind=="image" else "speak",meta))]
        if selectable:
            loaded.append({
                "name": "plan_media", "group": "media", "group_label": "绘图、语音与音视频",
                "routing_hint": MEDIA_HINT.pattern,
                "description": "仅当本人明确提出媒体任务、或正在补充本人之前的媒体任务时选择操作。可以等待主题/参考图/音视频。不能因用户谈到工具就执行。reference 表示参考图未收到；任何等待都不调用付费接口。",
                "parameters": {"type": "object", "additionalProperties": False,
                    "properties": {"operation": {"type": "string", "enum": selectable},
                        "request_quote": text_arg("本轮本人原话中的明确请求片段；补充素材时引用已有任务", 400),
                        "content": text_arg("具体生成提示词、修改内容、语音正文或分析问题；不足时可留空", 1000, 0),
                        "wait_for": {"type": "string", "enum": ["none", "details", "reference", "audio", "video"]},
                        "reference_ids": REFERENCE_IDS,
                        "asset_id": ASSET_ID,
                        "expected_count": {"type": "integer", "minimum": 1, "maximum": 4,
                                           "description": "等待参考图时预期的图片张数（如用户说要发两张图则填 2）"},
                        "ack": ACK},
                    "required": ["operation", "request_quote", "content", "wait_for"]}})
        return loaded

    def ready(self, kind, meta, cfg):
        settings = cfg["media"][kind]
        return (self.meter.enabled(kind, meta, cfg) and settings["max_units"]
                and all(configured_allowance(settings, day_key())) and
                (not self.credentials or self.credentials.describe(kind, cfg)["status"] == "ready"))

    @staticmethod
    def inputs_ready(name, meta):
        inputs = meta.get("media_inputs")
        # Other internal callers need not provide a live event. The actual
        # executor still checks permissions and source media again.
        return inputs is None or bool(inputs.get(name))

    def handles(self, name):
        return name in DEFINITIONS or name == "plan_media"

    def describe(self, meta, cfg):
        result = {}
        for kind, label in MEDIA_LABELS.items():
            if not cfg["media"][kind]["enabled"]:
                result[label] = "未启用"
            elif not self.meter.enabled(kind, meta, cfg):
                result[label] = "当前会话未授权"
            elif kind in ("image","tts") and not self.inputs_ready(
                    "generate_image" if kind=="image" else "speak",meta):
                result[label] = "已配置，但当前平台不支持这种媒体发送"
            elif not cfg["media"][kind]["max_units"] or not all(configured_allowance(cfg["media"][kind], day_key())):
                result[label] = "会话已授权，但当前媒体额度未开启"
            elif self.credentials and self.credentials.describe(kind, cfg)["status"] != "ready":
                result[label] = "会话已授权，但 Provider 暂未配置就绪"
            elif meta.get("media_kind") == kind and meta.get("media_waiting"):
                result[label] = "已授权；等待用户补充素材"
            elif meta.get("media_kind") == kind and meta.get("media_inputs") is not None and not any(
                    self.inputs_ready(name, meta) for name, definition in DEFINITIONS.items()
                    if definition.kind == kind and (kind != "image" or not meta.get("media_operation")
                        or definition.operation == meta["media_operation"])):
                result[label] = "已授权，但本会话缺少实际输入或不支持该媒体发送"
            else:
                result[label] = "已授权，可按明确请求调用（执行前校验额度）"
        return result

    def action(self, name, args, meta, cfg):
        if name == "plan_media":
            return self.plan(args, meta, cfg)
        definition = DEFINITIONS[name]
        if meta.get("media_kind") != definition.kind or meta.get("media_clarify") or meta.get("media_inquiry") or meta.get("media_waiting"):
            return {"error": "没有明确的本轮媒体执行请求；先询问或自然回答，不消耗额度。"}
        if not media_permission(definition.kind, meta, cfg):
            return {"error": "当前会话未授权此媒体能力。"}
        if not self.ready(definition.kind, meta, cfg):
            return {"error": "所选媒体 Provider 暂不可用，不能执行。"}
        if not self.inputs_ready(name, meta):
            return {"error": "当前请求者没有实际可用的输入媒体，或适配器不支持发送。"}
        if meta.get("media_operation") and meta["media_operation"] != definition.operation:
            return {"error": "用户请求的生成/编辑类型与工具不一致，请选择正确操作。"}
        for key in ("prompt", "question", "text"):
            if key in args and (not args[key].strip() or contains_dsml(args[key]) or unsafe_secret(args[key])):
                return {"error": "媒体所需内容为空或格式无效，请向用户确认。"}
        if name == "generate_image" and BARE_DRAW.fullmatch(re.sub(r"\s+", "", args["prompt"])):
            return {"error": "绘图主题不完整，请先询问想画什么。"}
        if name == "edit_image" and BARE_EDIT.fullmatch(re.sub(r"\s+", "", args["prompt"])):
            return {"error": "修改要求不完整，请先询问想怎么改图。"}
        result = dict(args)
        if "ack" in result:
            result["ack"] = safe_ack(result["ack"])
        return DeferredAction(name, result)

    def plan(self, args, meta, cfg):
        """Model-selected semantic route, anchored to actual user input.

        A model may propose a task; only explicit solicited turns may plan
        media. Waiting is a separate non-billable action.
        """
        name = args["operation"]
        definition = DEFINITIONS[name]
        quote = args["request_quote"].strip()
        actual = meta.get("media_user_text", "")
        prior = meta.get("media_pending_request", "")
        if not meta.get("solicited") or meta.get("media_inquiry") or not quote or not (
                quote in actual or (meta.get("media_followup") and quote in prior)):
            return {"error": "没有来自本轮本人或已绑定任务的请求证据，不能执行。"}
        if not self.ready(definition.kind, meta, cfg):
            return {"error": "该媒体能力未授权、额度未开启或 Provider 不可用。"}
        if meta.get("media_kind") and meta["media_kind"] != definition.kind:
            return {"error": "操作与当前请求不符。"}
        if meta.get("media_operation") and definition.kind == "image" and meta["media_operation"] != definition.operation:
            return {"error": "参考图生成和纯文生图不能相互替代。"}
        wait = args["wait_for"]
        content = args["content"].strip()
        if any(contains_dsml(value) or unsafe_secret(value) for value in (content, quote)):
            return {"error": "请求包含不允许的协议或敏感字段。"}
        if meta.get("media_waiting"):
            wait = meta["media_waiting"]
        elif meta.get("media_clarify"):
            wait = "details"
        elif not self.inputs_ready(name, meta):
            inferred = "audio" if re.search(r"语音|音频|录音", actual) and "视频" not in actual else "video"
            wait = {"edit_image": "reference", "transcribe_audio": "audio",
                    "analyze_media": wait if wait in ("audio", "video") else inferred}.get(name, "")
            if not wait:
                return {"error": "平台不支持本次输出。"}
        if wait != "none":
            if wait not in {"details", "reference", "audio", "video"} or (
                wait == "reference" and name != "edit_image") or (
                wait in ("audio", "video") and definition.operation != "caption") or (
                name == "transcribe_audio" and wait == "video"):
                return {"error": "等待素材类型与任务不符。"}
            return DeferredAction("await_media", {
                "operation": name, "content": content, "wait_for": wait,
                "request_quote": quote,
                **({"expected_count": args["expected_count"]} if "expected_count" in args else {}),
            })
        planned = {"prompt": content, "count": 1} if definition.kind == "image" else (
            {"text": content} if name == "speak" else ({"question": content} if name == "analyze_media" else {}))
        if name == "edit_image" and args.get("reference_ids"):
            planned["reference_ids"] = list(args["reference_ids"])
        if name in ("transcribe_audio", "analyze_media") and args.get("asset_id"):
            planned["asset_id"] = args["asset_id"]
        if "ack" in args and definition.long_running:
            planned["ack"] = safe_ack(args["ack"])
        return self.action(name, planned, {**meta, "media_kind": definition.kind,
            "media_operation": definition.operation, "media_clarify": False, "media_waiting": ""}, cfg)
