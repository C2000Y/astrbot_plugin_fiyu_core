> 历史快照，保留当时的结论、版本和章节编号。当前状态见[交付记录](../../RELEASE.md)，旧章节见[历史对照](../legacy/HISTORY.md)。

# Fiyu Core v0.3.13

基于 v0.3.12 开发，目标宿主为 AstrBot 4.29.3 / 4.29.4。本版先交付日志诊断，用于实机复盘联网查询和 QQ 图片识别。

## 查看同一轮

打开「用量与日志 → 运行日志」，点击轮次编号或输入 `turn_id` 筛选。轮次编号采用该批最后一条入站消息的内部编号。`message_seqs` 列出合批消息，`message_seq` 标识实际处理的消息，`call_id` 在同轮内区分并行、重试与后续调用，`parent_call_id` 指向上层调用。日志筛选在所选统计日内附带同会话关联消息的入站和图片归档事件。

在 `TOKEN/model_call` 对照 `input_other`、`cached`、`output`、`estimated` 和 `elapsed_ms`。用 `WEB/request` 核对外部请求、状态、耗时和供应商报告的用量。`REPLY/submitted_to_adapter` 记录实际提交段数和状态，QQ 客户端收件情况以实机为准。

## 公开查询和图片

- 在配置中心「日志与运维」启用「公开查询诊断」后，群聊的 `WEB/outbound_search` 记录实际搜索词，`ranked_results` 记录前六条公开结果。`model_evidence` 记录主模型收到的公开证据的有限摘录和来源，并与对应的模型调用共用 `call_id`。
- `WEB/followup` 说明程序读原文、辅助模型从不完整证据补查或主模型提出追加查询等已知触发条件。`cache_hit` 的 `source` 区分本轮复用和会话缓存。
- `MEDIA/image_received`、`VISION/image_association`、`image_download`、`image_archive`、`analysis_requested` 和 `image_summary` 使用 `asset_ids` 串联图片处理过程。`response_shape` 的 `status` 区分成功观察、空结果和无效格式。原图地址、文件路径和图片描述正文均不进入这些事件。
- 公开查询诊断默认关闭，仅群聊可记录正文摘录。摘录和限定长度的来源标识经过凭据过滤，来源地址省略查询参数与片段。关闭后，已产生的日志按现有轮转和保留策略清理。

## 升级与回退

1. 停止插件，备份完整数据目录，并保留 v0.3.12 安装包。
2. 上传 `Fiyu-Core-v0.3.13.zip`。确认显示 v0.3.13，原有数据结构无需迁移。旧日志可继续按日期、模块和关键词查询。
3. 先用默认配置检查普通聊天，再按 [TESTING.md](../legacy/TESTING.md) 的 `LOG-01`～`LOG-04` 验收。查询与基本识图诊断可在 `INFO` 查看，逐段发送和详细寻址使用 `DEBUG`。
4. 回退时停止插件，恢复升级前的数据备份和 v0.3.12 安装包。

真实 QQ 样本、实际供应商费用，以及后续查询编排、迟到图关联和 TinyFish 布局仍待验证或开发。
