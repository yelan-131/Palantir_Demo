# 审计查询、月度归档与历史版本检查

2026-12-13 · [数据库总览](README.md) · [验证记录](verification.md) · [存储容量](storage-profile.sql)

**当前策略是在线保留原表，离线保留可核验的加密副本。** 审批提交、物料申请和告警仍通过审计事件定位历史状态。按月删行会影响这些查询，也可能拆散主事件和明细。归档不会减少现有表的行数或磁盘占用。可按租户启用[独立的自动归档和保留策略](retention.md)。默认关闭，没有自动清理命令。

## 1. 管理员如何查看大量审计记录

[审计接口](../../../backend/app/api/admin.py)保留原有筛选、页码、总数及批次明细权限。首次查询先按资源类型和操作统计数量，再将各组合归入类别与风险，减少重复分类计算。

| 操作 | 查询方式 |
| --- | --- |
| 首次进入、刷新、跳到指定页、修改筛选或每页条数 | 使用页码查询，重新汇总所有符合条件的记录 |
| 连续下一页 | [管理页面](../../../frontend/src/pages/AccountCenter/index.tsx)传入上一页的 `next_cursor` 和 `include_summary=false`，保留上次完整查询的总数和分类统计 |
| 查看一笔导入的明细 | 继续调用 `GET /api/v1/admin/audit-logs/{event_id}/details`，核验该主事件归属，再按明细 ID 分页 |

`GET /api/v1/admin/audit-logs` 默认返回精确统计。关闭汇总时 `total`、`summary` 均为 `null`。末页的 `next_cursor` 为 `null`。传入 `cursor` 后用事件时间及 ID 继续向前读取，`page` 仅作回显。筛选条件或租户改变时从第一页重新取游标，错误游标返回 422。访问权限始终取自登录身份。

时间相同按 ID 降序，时间为空的事件排在末尾。游标不固定跨请求快照。浏览途中新增的较新事件和更新后的统计可回到第一页查看。历史回填或数据修正期间需要准确全量结果时，以同一事务内的月度核对为准。正文包含查询仍可能扫描大量文本。

## 2. PostgreSQL 可选索引

在 `backend/` 目录运行。脚本检查 `public.alembic_version` 和 `DATABASE_SCHEMA_MODE`，支持 `0060/public` 和 `0061`、`0062/domains`。索引覆盖整张表的所有租户。常规启动和数据库升级不会执行这一步。

```bash
python -m scripts.audit_indexes
python -m scripts.audit_indexes --apply
python -m scripts.audit_indexes
```

| 索引 | 适用记录 | 查询键 |
| --- | --- | --- |
| `ix_audit_logs_root_time_id` | 主事件 | 租户、时间降序且空值最后、ID 降序 |
| `ix_audit_logs_detail_parent_id` | 明细 | 租户、主事件 ID、明细 ID |
| `ix_audit_logs_resource_history_id` | 有资源 ID 的事件 | 租户、资源类型、资源 ID、事件 ID |

[索引工具](../../../backend/scripts/audit_indexes.py)默认只读。先看预演结果、剩余磁盘与写入负载。执行时使用表所有者的独立直连会话，需具备目标 Schema 的建表权限。避开其他 DDL、版本迁移和长事务。并发建索引仍消耗 I/O、磁盘和写入资源，按条提交。若操作中断，核对实际目录及无效索引，再决定如何处理。脚本不会接管同名异构、无效或未打标的索引。

回退先用 `python -m scripts.audit_indexes --drop` 查看范围，再用 `python -m scripts.audit_indexes --drop --apply`。只移除定义与本工具标记均相符的索引。历史索引和其他账号预先创建的等效索引保持原样。

## 3. 按租户和月份创建审计副本

以下 Bash 示例均在 `backend/` 目录运行。使用能核对事件归属的维护只读账号，先确认连接的数据库与租户。PostgreSQL 使用只读可重复读快照，SQLite 仅打开已存在的数据库文件。命令输出计数与摘要，不输出事件正文、IP 或账号。统计中的 `event_bytes` 是规范化事件行的 UTF-8 字节数。

```bash
scope=(--tenant-id 3 --month 2026-10)
python -m scripts.audit_archive "${scope[@]}"
```

- 月份按数据库原有无时区事件时间计算，范围为月初至下月初，左闭右开。以**主事件月份**为准。10 月 31 日发起、11 月 1 日写入明细的批次全部归入 10 月，11 月的归档不会重复写入。
- `roots` 和 `details` 分别为主事件数和明细数，`cross_month` 为跨月明细数。`undated_details` 随父事件保留，`undated_roots` 是整个租户无法归月的主事件数，须另行核对。缺少父事件、跨租户关联或嵌套批次会阻止对应归档。
- `max_event_id` 记录该快照中本批事件的最大 ID，不能单独用作增量条件。可能有迟到的明细或延迟提交。重复核对应使用 `compare`。
- 先确认数据保留、访问、冻结和备份策略。将独立生成的 32 字节随机密钥以 64 个十六进制字符通过环境变量 `AUDIT_ARCHIVE_KEY` 注入维护进程，密钥与归档分开保管，记录使用的密钥版本。避免复用应用密钥、传入命令行、打印到日志或写入仓库。丢失密钥无法解密。

```bash
umask 077
private_dir="$(mktemp -d "$HOME/audit-recovery.XXXXXXXX")" || exit 1
file="$private_dir/tenant-3-2026-10-v1.mfa"
python -m scripts.audit_archive "${scope[@]}" --action archive --file "$file"
python -m scripts.audit_archive "${scope[@]}" --action archive --file "$file" --apply
python -m scripts.audit_archive "${scope[@]}" --action verify --file "$file"
python -m scripts.audit_archive "${scope[@]}" --action compare --file "$file"
```

[归档工具](../../../backend/scripts/audit_archive.py)按批读取原始字段，保留变更前后原文、操作来源、关联资源与 AI 运行标识。[文件格式](../../../backend/scripts/audit_bundle.py)使用 gzip 和 AES-256-GCM。先校验认证标签再解压，写入后自动读回核对 SHA-256。只发布完整的新文件，拒绝空批次和已有目标。输出目录使用受限本地文件系统，需支持硬链接。归档目录须可写且仅授权运维人员可访问。核验时会在该目录暂存解密后的压缩数据和用于查重的事件 ID。为这些临时文件及恢复库预留空间。恢复目标也应使用私有目录。容器中运行时应将输出目录单独挂载到持久介质。

`verify` 仅核验归档文件和范围。它无法证明源库此后未变。`compare` 重新读取源库同一租户和月份，若 `matches_current=false` 则返回非零退出码。核对迟到事件或变更原因后，用另一个文件名重新归档，保留原副本和两次核对记录。跨系统备份时另行保存可信清单。单月副本不代替数据库全量备份。

## 4. 离线恢复与查阅

```bash
target="$private_dir/tenant-3-2026-10-check.sqlite"
python -m scripts.audit_archive "${scope[@]}" --action restore --file "$file" --target "$target"
python -m scripts.audit_archive "${scope[@]}" --action restore --file "$file" --target "$target" --apply
sqlite3 -readonly "$target" 'SELECT tenant_id, count(*), count(parent_event_id) FROM audit_logs GROUP BY tenant_id'
unset AUDIT_ARCHIVE_KEY
```

预演只验证归档。执行恢复时在独立 SQLite 文件中重建审计表、主外键和查询索引，复读摘要并运行完整性与外键检查。恢复不会连接在线数据库。**恢复库包含明文和敏感操作记录**，只交给有权限的人员在受限目录内查阅，按本单位制度保管。若需回灌在线系统，另行检查 ID 冲突、业务依赖和完整备份，本工具不提供直接回灌。

## 5. 流程、表单和页面的历史版本

```bash
python -m scripts.history_profile --tenant-id 3
python -m scripts.config_history --tenant-id 3 --kind workflow --id 42
```

[历史盘点](../../../backend/scripts/history_profile.py)输出 `totals`、`by_month` 和 `workflow_instances`。月份按发布时间计算，缺失时回退创建时间，页面使用创建时间。仅统计版本行明确属于该租户的数据。

| 版本 | 正文字节 | 需要单独保留的引用 |
| --- | --- | --- |
| 流程 | `config` 及 `form_config` | 定义当前版本，以及任意状态的实例固定引用的版本 |
| 表单 | `snapshot` | 每张表单最新的 published 或 active 版本 |
| 页面 | `definition` | 页面指向的已发布版本 |

父记录缺失、归属异常、版本号重复或非法、时间未知都会标记。按项统计可能重叠，`flagged_versions` 与 `flagged_bytes` 按并集计算。有实例未固定版本或找不到快照时，先核对定义历史。**未标记不等于可删除**。统计未遍历动态单据的 schema 版本、配置正文中的嵌套引用、外部消费方，也不包含派生列、索引和物理存储开销。版本定义和业务快照均留在原表。
