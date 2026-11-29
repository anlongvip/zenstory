# 自托管 DeepKey Flash 兼容

## Problem

DeepKey 的现有令牌不提供 ZenStory 默认的 `deepseek-flash`，用该名称请求得到 503。令牌可以调用 `deepseek-v4.1-flash`，但免费版预算拒绝未登记价格的模型。新部署的数据库也尚未配置长篇、短篇或短剧写作提示词，工作台会在调用模型之前报错。

## Decision

- 自托管实例使用原有 DeepKey 令牌，设置 `LLM_PRIMARY_MODEL=deepseek-v4.1-flash`。默认供应商、模型和原有价格版本保持不变。
- 新模型使用独立的站内估算价格版本 `deepkey-v41-flash-2026-11`。以目录基准费率对应的档位估算，不套用 DeepSeek 官网的低谷时段折扣，也不把站内估算视为中转站实扣账单。
- 在后台创建并重新加载三个缺失体裁的基础提示词，不修改账号套餐或支付设置。

## Alternatives considered

- 只修改模型环境变量：无需改镜像，但免费版预算仍拒绝调用。
- 升级管理员的站内权益：可以避开免费版预算检查，但会改变账号权益，且没有解决模型估算缺失。

## Consequences

- `prod-v2026.11.28.5` 自托管部署由 `/opt/zenstory/deploy/compose.mirror.yml` 只读挂载 `/opt/zenstory/deploy/overrides/deepkey/pricing.py`；仅重建后端，不迁移数据库。后端环境文件和镜像覆盖配置均有修改前备份。
- 下一次部署若镜像已经包含此兼容，可移除该挂载；否则应基于新镜像中的 `pricing.py` 重做兼容并验证，避免旧文件遮盖上游定价变更。
- 定价测试 29 项通过。工作台长篇项目的实测消息获得「连接成功」，后端记录 `deepseek-v4.1-flash` 正常完成，免费额度正常计入 1 条。短篇和短剧提示词已启用，未另发生成请求。
