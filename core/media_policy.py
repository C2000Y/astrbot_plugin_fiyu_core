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

    fields = [
        spec("enabled", "启用", False, "仅对已接管、明确授权的会话开放。"),
        spec("provider", "Provider", DEFAULT_MODELS[kind],
             "优先选择 AstrBot 已配置的模型。原始模型名兼容自动匹配及环境变量备用方案。", widget=kind+"_provider"),
        spec("allowed_groups", "授权群", [], "须同时通过全局会话白名单。", widget="groups"),
        spec("allow_private", "允许已接管私聊", False, "仍须在私聊白名单中。"),
        spec("max_units", f"单次上限（{unit}）", maximum, low=0, high=MAX_UNITS[kind]),
        spec("daily_units", f"每日上限（{unit}）", daily, low=0, high=DAILY_MAX[kind]),
        spec("scope_daily_units", f"每会话每日上限（{unit}）", daily, low=0, high=DAILY_MAX[kind]),
        spec("timeout_seconds", "超时（秒）", 180 if kind == "image" else 35,
             "包含供应商处理和等待；超时后不自动重复付费请求。", low=5, high=TIMEOUT_MAX[kind]),
        spec("price_per_unit", "每单位估算价（元）", 0.0, "仅为成本估算，并非实际账单。", low=0, high=10000),
        spec("free_only", "仅限本地免费额度", False, "供应商是否停止计费由其账户设置决定。"),
        spec("free_units_per_day", f"每日免费限额（{unit}）", 0, low=0, high=DAILY_MAX[kind]),
        spec("free_until", "免费有效期", "", "格式 YYYY-MM-DD；空值表示未设有效免费期。"),
    ]
    if kind == "image":
        fields.append(spec("size", "绘图尺寸", "1024*1024", choices=["1024*1024", "1280*720", "720*1280", "2048*2048"]))
    if kind == "tts":
        fields.extend([spec("text_with_audio", "同时提交文字", False),
                       spec("fallback_text", "合成失败时回退文字", True)])
    for entry in fields:
        if entry["key"] == "provider":
            entry["fallback_options"] = list(DASHSCOPE_MODEL_TYPES.get(kind, ()))
    return fields


def media_defaults(kind):
    return {f["key"]: f["default"] for f in media_fields(kind)}


def validate_media(kind, settings):
    default = media_defaults(kind)
    if not isinstance(settings, dict) or settings.keys() - default.keys():
        raise ValueError("未知媒体配置项")
    merged = {**default, **settings}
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
    provider = merged["provider"].strip()
    if len(provider) > 160 or unsafe_secret(provider) or (merged["enabled"] and not provider):
        raise ValueError("Provider ID 无效")
    merged["provider"] = provider
    if merged["free_until"]:
        date.fromisoformat(merged["free_until"])
    return merged
