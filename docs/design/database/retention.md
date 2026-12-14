# 冷热分层、历史保留与自动归档

2026-12-13 · [数据库运维中心](operations-center.md) · [数据库总览](README.md) · [单月核验与恢复](audit-history.md) · [验证记录](verification.md)

**目标是为较早的审计事件建立可独立恢复的冷副本。** 在线库仍保存原始事件和全部历史版本。审批根据提交事件判断[字段权限](../../../backend/app/services/workflow_field_policy.py)，[物料审批](../../../backend/app/services/material_workflow.py)和[告警](../../../backend/app/api/alerts.py)仍需回读事件。冷副本不释放在线表空间。本批没有自动删行、删副本、回灌、分区迁移或法定保留期假设。

## 1. 保留范围

复制[示例策略](../../../docker/audit-policy.example.json)到独立的运维目录。每个实例只处理一个租户，命令行和文件中的租户必须一致。示例值供试运行，正式使用前由业务负责人确认保留期限和冻结清单。

| 字段 | 示例 | 含义 |
| --- | --- | --- |
| `version`、`tenant_id` | 1、3 | 策略格式及单个租户编号 |
| `enabled` | false | 关闭写入，仍可查看计划和已存清单 |
| `hot_months` | 3 | 当月及之前 3 个完整自然月留在热层。允许 1 至 1199 |
| `review_after_months` | 36 | 月龄超过此值仍保留并生成冷副本，同时提醒复核。须大于热月数，最多 1200 |
| `batch_months` | 2 | 每轮最多处理 2 个主事件月，含核验和重试。允许 1 至 24 |
| `hold_months` | `["2025-03"]` | 指定冻结月份，不处理该月的归档或轮转，原副本继续保存。示例文件默认空列表 |

例如运维进程本地日期为 2026 年 12 月，按示例期限，9 至 12 月为热数据，2023 年 12 月至 2026 年 8 月进入冷副本队列，更早的月份同时进入复核清单。冻结优先。未来月份单列，不自动处理。按数据库原有无时区时间计算，进程时区应与业务月份一致。

- **审计按主事件归月**。跨月及没有时间的明细跟随主事件。涉及跨月冻结时需要把主事件月份列入冻结清单。无时间或非法时间的主事件计入 `undated_roots`，不参与自动归档。孤立、跨租户、嵌套或无法归月的明细计入 `unresolved_details`，整轮暂停写入新副本。
- **配置只盘点**。[历史版本盘点](audit-history.md#5-流程表单和页面的历史版本)按发布时间或创建时间统计流程、表单和组件页。当前版本、被实例引用的版本、异常、冻结、未来及无法归月的版本进入 `protected`。其余按 `hot`、`cold`、`review` 互斥计数和计算正文字节。统计不覆盖配置正文内嵌引用或外部使用者。先核对 `workflow_instances` 中未固定和缺失快照的实例。
- 每轮按租户读取一次审计库存和一次版本盘点。每个归档月另取一致的只读快照。报告中的 `audit.months` 和 `never_archived` 是本轮开始前的统计，实际动作看 `results`。运行期间写入的记录会在后续轮次重新核对。

## 2. 预演和单次执行

以下示例在 `backend/` 目录运行。使用 Linux 等支持目录锁、硬链接和原子替换的本地 POSIX 文件系统。冷层可挂载独立磁盘。预先创建绝对路径的私有目录，实际运行账号拥有该目录，权限 0700。勿使用符号链接、代码仓库、Web 静态目录、附件目录或不保证锁语义的跨主机文件系统。仅授权维护进程写入。

1. 显式设置 `DATABASE_BACKEND=postgresql` 及正确的连接参数。独立只读账号需要访问迁移版本、租户、审计、三类配置及版本表和流程实例，且能检查跨租户父事件 ID。分域库涉及 `public`、`iam`、`audit`、`workflow`、`studio`。SQLite 仅用于本地检查，需指定 `DATABASE_BACKEND=sqlite` 和已有的 `SQLITE_DB_PATH`。
2. 密钥只注入维护进程的 `AUDIT_ARCHIVE_KEY`。使用独立随机的 32 字节密钥，编码为 64 个十六进制字符，与备份分开保管。首次空目录预演无需密钥，已有签名清单的目录需用原密钥。保存密钥版本。禁止将密钥写进策略、命令行、日志或仓库。
3. 核对租户、时区、冻结范围、写入位置、剩余磁盘和首次预演结果。核对无误后在策略中开启 `enabled`，再单独执行一次。

```bash
scope=(--tenant-id 3 --policy /etc/manufoundry/audit-3/policy.json --root /mnt/audit-cold)
python -m scripts.audit_retention "${scope[@]}"
python -m scripts.audit_retention "${scope[@]}" --action run --apply
python -m scripts.audit_retention "${scope[@]}" --action status
```

`plan` 为默认动作，不写清单或文件。`status` 不访问源库，核对清单签名、文件存在性、权限与大小，返回最近一轮状态及各月记录。空目录的 `last_run` 为 null。它不能替代文件解密核验或证明进程仍在线。

## 3. 自动执行和暂停

```bash
python -m scripts.audit_retention "${scope[@]}" --action watch --interval-hours 24 --apply
```

[维护进程](../../../backend/scripts/audit_retention.py)启动时执行一次，每轮结束后等待指定小时数再运行，间隔 1 至 168 小时，默认 24。每轮重新读取策略。关闭 `enabled` 后下一轮返回 `disabled`。紧急冻结时先停止进程再更新策略并复查进行中的月份。重启会立即重新评估。多个进程指向同一租户目录时只有一个写入者能持锁。不要同时配置其他定时器。

需要从 Web 调整策略及跟踪任务时，请使用[管理中心接入配置](operations-center.md)，不要为同一租户重复启用两个进程。

单独运行维护进程时，也可通过[独立 Compose 文件](../../../docker/docker-compose.audit.yml)运行。已有后端服务和数据库均无需重启。为每个租户指定独立项目名，仅连接已有数据库网络。

| 配置位置 | 设置 |
| --- | --- |
| Compose 参数文件 | `AUDIT_IMAGE` 为包含当前脚本的后端镜像，`AUDIT_NETWORK` 为现有数据库网络名，`AUDIT_UID` 和 `AUDIT_GID` 为非 root 数字身份，`AUDIT_TENANT_ID` 为租户 ID |
| 同一参数文件 | `AUDIT_RULES_DIR` 是只含 `policy.json` 的只读目录，`AUDIT_COLD_DIR` 为私有持久目录，`AUDIT_ENV_FILE` 为单独的维护环境文件。均用已有绝对路径。可设置 `AUDIT_INTERVAL_HOURS` 和 `AUDIT_TIMEZONE`，默认 24 与 Asia/Shanghai |
| 维护环境文件 | 仅包含只读连接的 `POSTGRES_HOST`、`POSTGRES_PORT`、`POSTGRES_DB`、`POSTGRES_USER`、`POSTGRES_PASSWORD` 及归档密钥。访问限运维人员，不挂载 Web 进程的环境文件。容器需要有权读取策略 |

从仓库根目录执行。不要打印展开的 Compose 配置，避免环境变量出现在终端记录里。

```bash
job=(docker compose -p audit-3 --env-file /etc/manufoundry/audit-3.compose.env -f docker/docker-compose.audit.yml --profile audit)
"${job[@]}" config --quiet
"${job[@]}" run --rm --no-deps audit-retention --tenant-id 3 --policy /rules/policy.json --root /cold --action plan
"${job[@]}" up -d audit-retention
"${job[@]}" logs --tail 5 audit-retention
```

暂停时在同一终端执行 `"${job[@]}" stop audit-retention`。停止不会删除持久文件。启动前确认目录挂载和属主确实指向预期的冷存储。进程不使用 Web 的定时任务接口。该接口目前只记录触发动作。请监控每轮 JSON 中的状态、延迟和持续未覆盖的月份，并为超过一个运行周期仍无输出设置告警。

## 4. 归档目录和异常处置

每轮先处理从未尝试的最早月份，再按上次尝试顺序轮转。失败月份会重试，避免独占队列。月数上限限制归档及核验的月份数，不限制单月体积或每轮库存查询开销。大表上线前请在授权副本评估扫描、临时空间和长快照开销。

- `tenant-3/catalogue.json` 使用从独立归档密钥派生的 HMAC 密钥认证。清单绑定租户与源库连接位置的指纹。换主机名、库名、SQLite 路径或密钥时，先核实来源。新目录重新建副本，保留旧清单、密钥和文件。不要手改清单或在不同库间复用同一目录。
- `YYYY-MM-<摘要>.mfa` 按规范化事件的 SHA-256 命名。新文件先加密和读回，验证后发布。相同内容复用，迟到或更正生成另一份，旧版继续保留。轮到已归档月时解密核验当前副本、额外核验上次检查最早的一份旧版，再比对源库。每个摘要单独记录检查顺序。发现损坏后，暂停该月的新副本发布，其他旧版仍继续轮检，失败标记保留到相应文件重新核验成功。预留暂存和离线恢复空间。
- `ok` 或 `disabled` 的单次执行返回 0。其余状态返回非零。出现 `source_mismatch` 时停止写入副本，按原配置核实源库。`blocked` 需检查文件缺失、字节数异常、源月消失和无法归属的明细。此时暂停生成新副本，继续按批次核验已有冷副本。正式运行会记录所有异常文件的摘要，包括本轮未抽到的旧版。恢复原文件大小后，该月仍需逐个通过完整核验才能继续发布。`checked_only` 表示本次只做文件核验。`attention` 需检查未归月主事件、上次中断或失败的月份。`failed_verification` 标出核验失败的月份，`status` 中该月的 `invalid_copies` 记录受影响的摘要。`failed` 检查策略、目录权限、锁、密钥与只读连接。守护进程输出结果后等待下轮，外部监控还需关注无日志的情况。
- 进程中断后在相同目录重新运行。发布前已记录待完成摘要，轮到该月时先核验已发布文件。无法读取策略、获取锁或认证清单时无法更新持久状态，请同时检查最新的任务输出。若看到 `running` 或 `interrupted`，检查进程、磁盘与清单。操作系统强制终止可能留下私有临时文件，确认没有运行中的作业后再人工检查。**不要删除旧副本来解除阻断**。
- 按 `status` 输出的月份和 `current` 找到当前文件，用[单月工具](audit-history.md#4-离线恢复与查阅)执行 `verify`、`compare` 和独立 `restore`。旧版与当前源库可能不一致。冷层应连同清单独立备份并定期演练。清单认证无法防止整目录被回滚到过去的有效版本，仍需外部可信备份和留存记录。
