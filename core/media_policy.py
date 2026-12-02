"""Configuration and accounting units for optional media calls."""

from __future__ import annotations

import math
import re
from datetime import date
from urllib.parse import urlsplit

from .util import unsafe_secret

MEDIA_UNITS = {"image": "images", "stt": "seconds", "tts": "characters", "omni": "tokens"}
MEDIA_LABELS = {"image": "绘图与编辑", "stt": "语音识别", "tts": "语音合成", "omni": "音视频理解"}
DASHSCOPE_MODEL_TYPES = {
    "image": ("wan2.7-image", "wan2.7-image-pro"),
    "stt": ("fun-asr-flash-2026-06-15",),
    "tts": ("cosyvoice-v3.5-flash", "cosyvoice-v3.5-plus", "cosyvoice-v3-flash",
            "cosyvoice-v3-plus", "cosyvoice-v2"),
    "omni": ("qwen3.5-omni-plus", "qwen3.8-omni-flash"),
}
DEFAULT_MODELS = {"image": "wan2.7-image", "stt": "", "tts": "", "omni": "qwen3.8-omni-flash"}
WORKSPACE_ORIGIN = re.compile(r"https://[a-z0-9-]{1,60}\.(?:cn-beijing|ap-southeast-1)\.maas\.aliyuncs\.com")
OFFICIAL_ORIGINS = (
    "https://maas.qianwenaiapi.com",
    "https://dashscope.aliyuncs.com",
    "https://dashscope-intl.aliyuncs.com",
)
MAX_UNITS = {"image": 4, "stt": 120, "tts": 500, "omni": 100000}
DAILY_MAX = {"image": 100, "stt": 86400, "tts": 500000, "omni": 5000000}
TIMEOUT_MAX = {"image": 300, "stt": 180, "tts": 180, "omni": 300}
UNIT_LABELS = {"image": "张", "stt": "秒", "tts": "字符", "omni": "Token"}
MIB = 1024 * 1024
# Seven MiB of raw media encodes to < 10 MB including the data-URI prefix.
INLINE_BYTES = 7 * MIB
VIDEO_MAX_DEFAULT = 150
AUDIO_SOURCE_BYTES = 20 * MIB


def media_target(kind, settings):
    """One active target for permission, job dispatch and accounting."""
    if settings.get("backend") == "native":
        if kind == "stt":
            return settings.get("native_provider", "")
        if kind == "tts":
            return settings.get("native_model", "") if settings.get("native_voice") else ""
    return settings.get("provider", "")


def configured_allowance(settings, day):
    """Configured limit, before the persistent ledger's concurrent reservation."""
    total = settings["daily_units"]
    if settings["free_only"]:
        total = min(total, settings["free_units_per_day"]) if settings["free_until"] >= day else 0
    return total, settings["scope_daily_units"]


def speech_characters(text):
    # CosyVoice bills CJK ideographs twice; punctuation, kana, other letters
    # and spaces once. Use the provider's actual receipt when available.
    return sum(2 if (0x3400 <= ord(c) <= 0x9fff or 0xf900 <= ord(c) <= 0xfaff
                    or 0x20000 <= ord(c) <= 0x323af) else 1 for c in text)


def valid_origin(value):
    return isinstance(value, str) and (value in OFFICIAL_ORIGINS or bool(
        WORKSPACE_ORIGIN.fullmatch(value)
    ))


def native_origin(base):
    """Translate only a documented official provider URL, never an arbitrary relay."""
    try:
        parts = urlsplit(str(base).strip())
        if (parts.scheme != "https" or not parts.hostname or parts.username or parts.password
                or parts.port not in (None, 443) or parts.query or parts.fragment
                or parts.path.rstrip("/") not in ("", "/compatible-mode/v1", "/api/v1")):
            return None
        origin = "https://" + parts.hostname
        return origin if valid_origin(origin) else None
    except (ValueError, AttributeError):
        return None


def media_fields(kind):
    """Single source for UI labels, defaults, choices and numeric validation."""
    unit = UNIT_LABELS[kind]
    maximum = {"image": 1, "stt": 30, "tts": 150, "omni": 18000}[kind]
    daily = {"image": 2, "stt": 120, "tts": 600, "omni": 36000}[kind]
    unit_help = ("插件原生按计费字符预留（汉字双计、其余单计），供应商最终用量优先；AstrBot 路径按可得字符数估算。" if kind=="tts" else "")

    def spec(key, label, default, description="", *, low=None, high=None, widget=None, choices=None):
        result = dict(key=key, label=label, default=default, description=description,
                      type={bool:"boolean", int:"integer", float:"number", str:"string", list:"array"}[type(default)])
        if low is not None:
            result.update(min=low, max=high)
        if widget:
            result["widget"] = widget
        if choices:
            result["choices"] = choices
        return result

    fields = [spec("enabled", "启用", False, "仅对已接管、明确授权的会话开放。")]
    if kind in ("stt", "tts"):
        # Auto is only a migration compatibility value for old STT selections.
        fields.append(spec("backend", "执行方式", "astrbot",
            "只执行所选路径。切换保留两边的配置和同一份预算；失败不会自动重复付费调用。",
            widget="media_backend", choices=["astrbot", "native"] + (["auto"] if kind == "stt" else [])))
    provider_field = spec("provider", "Provider", DEFAULT_MODELS[kind],
        "优先选择 AstrBot 已配置的模型。原始模型名兼容自动匹配及环境变量备用方案。",
        widget="stt_host_provider" if kind == "stt" else kind+"_provider")
    if kind in ("stt", "tts"):
        provider_field["backend"] = "astrbot"
        provider_field["description"] = "调用 AstrBot 已配置的语音服务，不在肥鱼中重复维护密钥。"
    else:
        provider_field["fallback_options"] = list(DASHSCOPE_MODEL_TYPES[kind])
    fields.append(provider_field)
    if kind == "stt":
        fields.extend([
            {**spec("native_provider", "插件识别 Provider", DASHSCOPE_MODEL_TYPES["stt"][0],
                "选已配置的官方 Fun-ASR 模型或原始模型名，复用对应官方凭证。",
                widget="stt_native_provider"), "backend": "native",
                "fallback_options": list(DASHSCOPE_MODEL_TYPES["stt"])},
            spec("auto_transcribe", "接话时自动转写", True,
                "已授权的私聊、明确指向肥鱼或被读空气选中的语音先转写再回复。未选中的群聊语音不调用识别服务；显式转文字不受此开关影响。"),
        ])
    elif kind == "tts":
        fields.extend([
            {**spec("native_provider", "插件凭证 Provider", "",
                "选已有官方 Provider，复用同地域、同业务空间的密钥。空值使用同模型唯一匹配或显式设置的备用凭证。",
                widget="media_credential_provider"), "backend": "native"},
            {**spec("native_model", "合成模型", DASHSCOPE_MODEL_TYPES["tts"][0],
                "使用官方非实时 HTTP 接口；模型必须与音色匹配。",
                choices=list(DASHSCOPE_MODEL_TYPES["tts"])), "backend": "native"},
            {**spec("native_voice", "音色 ID", "", "完整的已有音色 ID，不填写 API Key。"),
             "backend": "native"},
        ])
    fields.extend([
        spec("allowed_groups", "授权群", [], "须同时通过全局会话白名单。", widget="groups"),
        spec("allow_private", "允许已接管私聊", False, "仍须在私聊白名单中。"),
        spec("max_units", f"单次上限（{unit}）", maximum, unit_help, low=0, high=MAX_UNITS[kind]),
        spec("daily_units", f"每日上限（{unit}）", daily, unit_help, low=0, high=DAILY_MAX[kind]),
        spec("scope_daily_units", f"每会话每日上限（{unit}）", daily, unit_help, low=0, high=DAILY_MAX[kind]),
        spec("timeout_seconds", "超时（秒）", 180 if kind == "image" else 35,
             "包含供应商处理和等待；超时后不自动重复付费请求。", low=5, high=TIMEOUT_MAX[kind]),
        spec("price_per_unit", "每单位估算价（元）", 0.0, "仅为成本估算，并非实际账单。", low=0, high=10000),
        spec("free_only", "仅限本地免费额度", False, "供应商是否停止计费由其账户设置决定。"),
        spec("free_units_per_day", f"每日免费限额（{unit}）", 0, low=0, high=DAILY_MAX[kind]),
        spec("free_until", "免费有效期", "", "格式 YYYY-MM-DD；空值表示未设有效免费期。"),
    ])
    if kind == "image":
        fields.append(spec("size", "绘图尺寸", "1024*1024", choices=["1024*1024", "1280*720", "720*1280", "2048*2048"]))
    if kind == "tts":
        fields.extend([{**spec("native_stream", "原生流式获取音频", True,
                       "直接接收合成音频块，避免结果 CDN 下载失败；关闭可用非流式接口。不重复生成。"), "backend":"native"},
                       spec("text_with_audio", "同时提交文字", False),
                       spec("fallback_text", "合成失败时回退文字", True)])
    if kind == "omni":
        fields.extend([
            spec("auto_understand", "接话时自动理解媒体", True,
                "视频被选中接话时理解；仅启用音视频理解而未启用自动语音转写时，也可理解语音。显式分析不受此开关影响。"),
            spec("video_max_mb", "原始视频上限（MB）", VIDEO_MAX_DEFAULT,
                "按 MiB（1024×1024 字节）计，原始附件流式接收上限，不是供应商 Base64 上限。",
                low=1, high=300),
            spec("video_max_seconds", "视频时长上限（秒）", 60,
                "超过上限时提示，不将截断片段当成完整视频。",
                low=1, high=300),
            spec("video_prefer_url", "优先媒体 URL", True,
                "仅转交已授权、已验证的 QQ 官方附件 HTTPS 地址。模型拉取失败不自动再次付费。"),
            spec("video_compress", "大视频自动压缩", True,
                "没有合适公网 URL 时，本地 FFmpeg 压缩并验证大小、时长及音轨，不改动原文件。"),
            spec("video_resolution", "压缩分辨率", 480,
                "480p／720p 压缩画幅上限。必要时降低帧率或码率，保留完整时长及音轨。",
                choices=[480, 720]),
        ])
    return fields


def media_defaults(kind):
    return {f["key"]: f["default"] for f in media_fields(kind)}


def validate_media(kind, settings):
    default = media_defaults(kind)
    if not isinstance(settings, dict) or settings.keys() - default.keys():
        raise ValueError("未知媒体配置项")
    merged = {**default, **settings}
    if kind == "stt" and "backend" not in settings and settings.get("provider"):
        merged["backend"] = "auto"
    for spec in media_fields(kind):
        key = spec["key"]
        value = merged[key]
        types = (float, int) if spec["type"] == "number" else (type(default[key]),)
        if type(value) not in types:
            raise ValueError(f"{key} 类型无效")
        if "min" in spec and (not spec["min"] <= value <= spec["max"] or not math.isfinite(value)):
            raise ValueError(f"{key} 范围 {spec['min']}～{spec['max']}")
        if "choices" in spec and value not in spec["choices"]:
            raise ValueError(f"{key} 选项无效")
    for key in ("provider", "native_provider", "native_voice"):
        if key not in merged:
            continue
        value = merged[key].strip()
        if key == "native_voice" and value:
            # Custom voice IDs may legitimately contain a hexadecimal suffix.
            invalid = not re.fullmatch(r"[A-Za-z0-9_.-]{1,256}", value) or value.lower().startswith(("sk-", "bearer-"))
        else:
            invalid = len(value) > 160 or unsafe_secret(value)
        if invalid:
            raise ValueError(f"{key} 无效")
        merged[key] = value
    if merged["enabled"] and not media_target(kind, merged):
        raise ValueError("所选执行方式需要 Provider 或有效模型与音色")
    if merged["free_until"]:
        date.fromisoformat(merged["free_until"])
    return merged
