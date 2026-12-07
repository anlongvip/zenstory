# 自托管镜像经 1ms 按来源标签拉取

## Problem

`da1016fcddf8a3f9f47ceb72c024f4db19c000c9` 的 GHCR 镜像由专属 1ms 域名提供，构建工作流已成功发布并按标签检查镜像。服务器 `prepare` 使用摘要地址执行 Compose 拉取时收到 404，尚未进入数据库备份、迁移或容器切换。失败发生在脚本保存目标请求之前，receipt 因而没有记录本次镜像摘要及 schema。

## Decision

先将目标 schema 和 `zhimo-<12 位提交号>` 标签写入 receipt，再从同一 1ms 专属域名按该来源标签拉取镜像并自动解析摘要。读取本地镜像元数据时强制核对完整源码 SHA 和唯一 RepoDigest；生成的 Compose overlay 固定为 `@sha256`，部署阶段继续使用本地摘要镜像。传输标签不得作为生产运行引用，也不允许直连 GHCR。

## Alternatives considered

- 继续让 Compose 直接按摘要拉取：生产引用最直观，但当前实际发布的 1ms 拉取路径对摘要返回 404，不能完成本次 `prepare`。
- 按 `latest` 或只按标签部署：命令简单，且能复用 1ms 标签路径；但标签可能改指向其他源码，削弱来源审计与回滚确定性，因此只用于拉取，不用于 Compose。
- 把镜像推送给服务器或绕开 1ms：可以避开当前代理行为；但新增传输/凭据路径，违背现有专属域名要求。

## Consequences

网络拉取使用与现有自托管镜像工作流一致的源码标签，生产仍按摘要锁定。receipt 会先保存标签/schema，再保存实际解析出的 digest；重试时校验同一来源标签仍指向同一 digest。若 1ms 连标签拉取也失败，错误将写入同一发布日志，数据库和容器保持不变。

## Validation

- `python -m unittest discover -s scripts -p test_selfhost_release.py -v`：9 项通过，包含 1ms 来源标签拉取、摘要和源码校验、失败后保留请求。
- `python -m py_compile scripts/selfhost-release.py`：通过。
- 本地从 1ms 专属域名匿名探测时 TLS 握手失败；该探测不代表服务器端登录态或 Docker 结果，不能代替服务器复跑。
- 修订版脚本尚未安装到服务器；本次目标镜像尚未切换上线。生产 API readiness 当前 200，数据库和 Redis 均健康。
