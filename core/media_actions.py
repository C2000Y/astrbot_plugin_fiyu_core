"""Declarative media capabilities for the native function-call registry.

The recognizer is a cheap routing/side-effect guard, not a command language.
The chat model interprets the request, chooses the tool and supplies its
creative prompt, speech or question. A bare request has no spend authority.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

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
DRAW = {
    "prompt": text_arg("可实际生成的具体画面提示词。依据本人明确需求；只在本人授权自由发挥时由你决定主题。"),
    "count": {"type": "integer", "minimum": 1, "maximum": MAX_UNITS["image"],
              "description": "图片张数，默认一张。"},
    "ack": ACK,
}
DEFINITIONS = {
    "generate_image": MediaDefinition("image", "draw", True,
        "根据用户明确绘图请求生成图片。需求没有主题且未授权自由发挥时先自然追问，不调用本工具。"
        "仅询问是否会画图不执行。自行组织具体提示词和开始回应。", DRAW, ("prompt",)),
    "edit_image": MediaDefinition("image", "edit", True,
        "依据明确要求编辑当前会话同一用户最近上传或引用的授权图片；缺少修改要求/原图时先询问。不能传 URL、路径或其他群的图。",
        DRAW, ("prompt",)),
    "transcribe_audio": MediaDefinition("stt", "caption", False,
        "将当前请求者近期实际收到的语音转换为文字。", {}, ()),
    "analyze_media": MediaDefinition("omni", "caption", True,
        "分析当前请求者实际收到的近期音频或视频，依据明确问题或用户授权的概述。不能读取任意链接。",
        {"question": text_arg("针对实际音视频的问题", 400), "media_type": {
            "type":"string", "enum":["auto","audio","video"], "description":"实际媒体类型"},
         "ack": ACK}, ("question",)),
    "speak": MediaDefinition("tts", "speak", False,
        "用户明确要求语音回复时，将你按人格组织好的实际回复合成为语音。",
        {"text": text_arg("最终要说的正文，不含代码块或工具标记", MAX_UNITS["tts"])}, ("text",)),
}

MEDIA_HINT = re.compile(r"画图|画画|画(?:个|只|一|张|幅|一下)|绘图|绘制|(?:生成|做|设计).*?(?:图像|图片|头像|图)|改图|修图|(?:修改|编辑).*?(?:图|照片)|语音|音频|视频|转写|转录|转文字|朗读|念给|说给.*听", re.I)
IMAGE_HINT = re.compile(r"画图|绘图|画画|绘制|画(?:个|只|一|张|幅|一下)|^(?:(?:你|请|帮我|给我|麻烦|能不能|可以|来))*画|改图|修图|(?:生成|做|设计|编辑|修改|改|修).*?(?:图|头像|照片)", re.I)
EDIT_HINT = re.compile(r"改图|修图|(?:编辑|修改|改|处理).*?(?:图|照片)|把.{0,16}(?:图|照片).{0,20}(?:改|换|变|调|去掉|加上)")
CAPABILITY_QUESTION = re.compile(r"^(?:你)?(?:会不会|会|支持|有没有|有|能不能|能|可以)(?:画图|绘图|画画|绘画|图像生成|语音回复|语音识别|语音转文字|转文字|视频理解)(?:工具|功能)?[吗嘛呢？?！!。]*$|(?:画图|绘图|语音|转文字).{0,8}(?:贵吗|收费吗|多少钱|支持吗|用什么模型)")
FREE_CREATIVE = re.compile(r"随便|自由发挥|你(?:自己)?想画|你喜欢|你决定|你来选|自己选")
BARE_DRAW = re.compile(r"^(?:(?:请|麻烦|拜托|帮我|给我|你|能不能|可不可以|可以|想|来|试着|赶紧|现在|一下))*"
                       r"(?:画(?:一?(?:张|幅|个|副))?(?:图|画|图片)?|绘图|绘画|生成(?:一张)?图片|来(?:一张|张)图)"
                       r"(?:(?:一下|试试|吧|吗|嘛|呗|啦|啊|可以吗|谢谢))*[。！!？?，,、:：]*$")
BARE_EDIT = re.compile(r"^(?:(?:你|请|帮我|麻烦|给我|可以|能不能))*"
                       r"(?:改|修|编辑|修改)(?:一下|个|一张|这张)?(?:图片|图|照片)"
                       r"(?:吧|呗|吗|嘛|一下)*[。！!？?，,、:：]*$")
CANCEL_MEDIA = re.compile(r"^(?:先别发|先别说|先别画|别画了|不用画了|不画了|取消(?:画图|绘图|生成|任务)?|算了|停一下|停止|不用回答了)[。！!？?，,~～\s]*$")


@dataclass(frozen=True)
class MediaIntent:
    kind: str = ""
    needs_details: bool = False
    inquiry: bool = False
    creative: bool = False
    followup: bool = False
    operation: str = ""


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
    if IMAGE_HINT.search(text) or EDIT_HINT.search(text) or fixed and fixed[0] == "image":
        free = bool(FREE_CREATIVE.search(text))
        # For the explicit fast path test the actual content, not the command prefix.
        body = fixed[1] if fixed and fixed[0] == "image" else text
        edit = bool(fixed and fixed[2] or EDIT_HINT.search(text))
        bare = not free and bool((BARE_EDIT if edit else BARE_DRAW).fullmatch(re.sub(r"\s+", "", body)))
        return MediaIntent("image", bare, creative=free, operation="edit" if edit else "draw")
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
    return DeferredAction("analyze_media", {"question": prompt[:400]})


class MediaActions:
    def __init__(self, meter, credentials=None):
        self.meter = meter
        self.credentials = credentials

    def specs(self, meta, cfg):
        if not meta.get("solicited") or meta.get("media_clarify") or meta.get("media_inquiry"):
            return []
        wanted = meta.get("media_kind")
        if wanted not in MEDIA_LABELS or not self.ready(wanted, meta, cfg):
            return []
        return [definition.spec(name) for name, definition in DEFINITIONS.items()
                if definition.kind == wanted
                and (not meta.get("media_operation") or meta["media_operation"] == definition.operation)
                and self.inputs_ready(name, meta)]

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
        return name in DEFINITIONS

    def describe(self, meta, cfg):
        result = {}
        for kind, label in MEDIA_LABELS.items():
            if not self.meter.enabled(kind, meta, cfg):
                result[label] = "当前会话未授权或未启用"
            elif not cfg["media"][kind]["max_units"] or not all(configured_allowance(cfg["media"][kind], day_key())):
                result[label] = "会话已授权，但当前媒体额度未开启"
            elif self.credentials and self.credentials.describe(kind, cfg)["status"] != "ready":
                result[label] = "会话已授权，但 Provider 暂未配置就绪"
            elif meta.get("media_inputs") is not None and not any(
                    self.inputs_ready(name, meta) for name, definition in DEFINITIONS.items()
                    if definition.kind == kind and (kind != "image" or not meta.get("media_operation")
                        or definition.operation == meta["media_operation"])):
                result[label] = "已授权，但本会话缺少实际输入或不支持该媒体发送"
            else:
                result[label] = "已授权，可按明确请求调用"
        return result

    def action(self, name, args, meta, cfg):
        definition = DEFINITIONS[name]
        if meta.get("media_kind") != definition.kind or meta.get("media_clarify") or meta.get("media_inquiry"):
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
