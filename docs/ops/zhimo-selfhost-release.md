# 智墨自托管发布

## 固定入口

此流程仅维护已有的 `/opt/zenstory` Compose 实例。上游 Railway/Vercel 发布流程不使用它。镜像仍由原 `Self-hosted ZenStory images` 工作流生成，服务器脚本不构建源码、不自动同步上游。

发布脚本源文件为 `scripts/selfhost-release.py`，安装到 `/opt/zenstory/deploy/selfhost-release.py`。参照 `scripts/selfhost-release.example.json` 创建同目录的 `selfhost-release.json`；GHCR 的 1ms 专属域名从个人控制台填写，实际配置和生产凭据不提交 Git。

## 每次更新

1. 确认工作区改动；同步上游到 Fork，保留品牌、支付和 DeepKey 定制。先对实际差异做相关验证，再复用目标提交已通过的 CI/E2E；不重复运行同一提交的成功检查。
2. 同步完成后立即触发原镜像工作流，让构建与独立检查并行。构建只交付镜像；生产切换仍等待必要检查通过。留空 `release_tag` 构建 Fork 的当次提交，确认 `zhimo-<12 位提交号>` 两个镜像均发布成功。
3. 审阅本次 Alembic 迁移，指定准确的目标 revision。无新增迁移时传入当前 schema，不能凭镜像的新旧猜测迁移版本。
4. 一次执行准备，再执行发布：

```sh
python3 /opt/zenstory/deploy/selfhost-release.py prepare \
  FULL_SOURCE_SHA REVIEWED_SCHEMA_REVISION

python3 /opt/zenstory/deploy/selfhost-release.py apply FULL_SOURCE_SHA
```

`prepare` 依据完整源码 SHA 生成版本标签，从最后一层 Compose 配置的 1ms 专属域名拉取前后端镜像并读取摘要，因此不用从 CI 日志手抄两个 digest。它检查镜像源码提交号、Alembic 命令入口和指定 revision。此阶段不会迁移或重启应用。

准备阶段通过 `zhimo-<12 位提交号>` 版本标签从同一个 1ms 专属域名拉取镜像，再核对本地镜像的完整提交号和 RepoDigest。生产 Compose 仍按解析出的 SHA-256 摘要锁定；标签只用于传输，避免代理只支持按标签解析、按摘要返回 404。receipt 会在网络拉取前记录版本标签和目标 schema，解析摘要后追加到记录中，失败后可直接核对并续跑。

`apply` 用生产 PostgreSQL 容器自带的客户端生成压缩备份，并以同一版本的 `pg_restore --list` 验证；随后迁移、切换 `server web`、核对版本/卷/schema/公网健康。保留 300 秒停止宽限期；数据库和 Redis 不参与重建。失败立即停在当前阶段，不自动降级数据库或重试生成请求。

## 中断与验收

- 每个提交的状态、日志、发布层和备份均位于 `/opt/zenstory/deploy/releases/FULL_SOURCE_SHA/`。`receipt.json` 保存阶段、旧配置链和验收结果；`release.log` 保存命令输出。目录和日志仅供服务器管理员读取。
- 输入中断后先读 receipt 和日志，再对同一提交重跑 `apply`。数据库已是目标版本则跳过迁移；前后端已使用目标镜像则只验收。同一服务器同时只允许一个发布脚本运行。
- 独立复核命令：`python3 /opt/zenstory/deploy/selfhost-release.py verify FULL_SOURCE_SHA`。它不会迁移或重启容器。
- 切换后新开工作台页面检查登录和项目读取，核对页脚源码链接；不刷新有未保存稿件的编辑页。真实付费生成、支付及上传写入需按本次需求另行验收。
- 回滚依据 receipt 的旧 Compose 文件链和对应部署记录。兼容性迁移通常保留已扩展 schema；不要自动回放数据库备份覆盖新数据。

## 浏览器终端

优先使用已有可用的 SSH/CLI 连接；用户要求浏览器时使用宝塔网页终端。脚本只需输入一条准备命令和一条发布命令，不再逐条拼接长命令。

向 xterm 输入长文本使用浏览器剪贴板写入，再对 `Terminal input` 发送 `Control+v`；先观察完整命令回显，再发送 Enter。不能将未执行的输入与下一条命令拼在一起。获取结果时读取阶段日志和最终 receipt，避免持续截图下载进度；普通拉取下载慢时不反复重启。浏览器连接失败只恢复一次，再转向已有可用连接或报告明确阻塞。

## 维护验证

```sh
python -m unittest discover -s scripts -p test_selfhost_release.py
python -m py_compile scripts/selfhost-release.py
```

服务器更新发布脚本后，先对当前已运行的提交执行 `prepare` 和 `verify`，确认真实 Compose 配置、镜像和公网读取正常；不为验证发布脚本重新部署当前应用。
