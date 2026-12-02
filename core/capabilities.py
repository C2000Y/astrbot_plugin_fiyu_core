"""Live ability inventory is independent of the model's selected tool set."""
from __future__ import annotations
from .access import trusted_features


class CapabilityManager:
    def __init__(self, actions):
        self.actions = actions

    def snapshot(self, meta, cfg, plan):
        # Do not expose credentials, implementation paths or other scopes.
        result = {plan.labels.get(group, group): "可按需发现"
                  for group in sorted(plan.available) if group != "media"}
        for group in ("memory","knowledge","dota_info","dota_stats","web","research"):
            if group not in plan.available:
                result[plan.labels[group]] = "当前未开放"
        result.update(self.actions.describe(meta, cfg))
        private_guest = not trusted_features(meta,cfg)
        if private_guest:
            result["图片理解"] = "当前私聊用户未授权"
        elif not cfg["reply"]["image_enabled"] or not cfg["models"]["vision_provider"]:
            result["图片理解"] = "未启用"
        else:
            result["图片理解"] = "已配置；仅实际收到并理解的图片可作为视觉证据，近期图片可按编号回看"
        if cfg["models"]["ocr_provider"] and cfg["reply"]["image_enabled"] and not private_guest:
            result["图片文字识别"] = "已配置"
        return result

