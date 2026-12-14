# 流程、表单与组件页面配置的 JSONB 迁移

2026-12-13 · [设计总览](README.md) · [分域前提](schema-migration.md) · [验证记录](verification.md)

**适用范围**　PostgreSQL 16、已完成 `0061` 分域和授权的库。日常部署不会自动切换。SQLite、`public` 和仍在 `0061` 的服务继续读取原列。本文操作未在现有业务库执行。

## 1. 原文与 JSONB 的分工

[迁移 0062](../../../backend/alembic/versions/0062_config_documents.py)为下列七个字段添加可空的 `<字段名>_jsonb` 列。原列继续用于写入、还原、导出和举证。新建和修改原文时，数据库触发器在同一事务内维护新列，旧应用和脚本写入也适用。直接改新列会按原文重新计算。历史数据单独回填。

| 分组 | 原字段 | 可选读取入口 |
| --- | --- | --- |
| `workflow` | `workflow.workflow_defs.config`、`workflow.workflow_def_versions.config`、`workflow.workflow_instances.workflow_state` | 实例列表按租户、流程和固定版本批量读发布配置。新旧结构与数值类型一致时才使用 JSONB。未固定版本的实例继续读当前定义 |
| `form` | `studio.forms.config`、`studio.form_versions.snapshot` | 表单版本列表在库内计算字段数、布局数，无需传输已转换的完整快照 |
| `page` | `studio.component_pages.draft`、`studio.component_page_versions.definition` | 组件页面版本列表只返回标题与组件数等摘要。缺少投影或结构异常时读取旧定义 |

审批执行、编辑保护、待办权限、下发任务、完整历史详情、草稿恢复及导出继续使用原路径。提交时的 `workflow_instances.form_data`、旧版无租户键的 `page_configs`、动态单据及凭据不在本次转换范围。已有系统设置使用的 JSONB 也保持原状。

**代价与收益**　保留两份表示会增加写入、磁盘占用和备份量。表单和页面列表可以减少传输的配置体积，流程双读会有额外开销。未添加全量 GIN 索引。上线前需要用目标库副本测量列表负载、审批写入延迟、数据库体积和复制延迟。

## 2. 预检、升级、回填

以下 Python 命令均在 `backend/` 目录执行。连接参数使用目标进程的 `POSTGRES_*`。以下示例使用租户 3 和流程组，实际按租户逐组核对。升级前在隔离副本验证备份恢复，核对 `public.alembic_version`、账号授权和可用空间。历史数据存在 `tenant_id IS NULL` 的表要另查归属，命令不会将它们归给默认租户。

1. 在 `0060` 使用 `DATABASE_SCHEMA_MODE=public`，或在 `0061` 使用 `domains`，先做只读检查。

```bash
python -m scripts.backfill_config_documents --tenant-id 3 --group workflow
```

2. 完成[分域与授权](schema-migration.md)后，保持三个读取开关为 `legacy`。安排短暂停写并排空连接，由迁移管理员执行下列命令。DDL 需要锁表，默认等待上限 5 秒。不会在迁移事务中扫描并改写全部历史行。完成后重启进程或重建连接池。

```bash
DATABASE_SCHEMA_MODE=domains python -m alembic upgrade 0062_config_documents
```

3. 用具备相应读写权限的维护连接，在 `DATABASE_SCHEMA_MODE=domains` 下先预览，再执行回填并复查。将分组替换为 `form`、`page` 可独立运行其余两组。

```bash
python -m scripts.backfill_config_documents --tenant-id 3 --group workflow
python -m scripts.backfill_config_documents --tenant-id 3 --group workflow --apply --batch-size 200
python -m scripts.backfill_config_documents --tenant-id 3 --group workflow
```

[回填命令](../../../backend/scripts/backfill_config_documents.py)按各表开始时的最大 ID 分页。每批独立提交，更新条件包含租户、主键和新列仍为空。触发器根据锁定后的当前原文生成新列，写后检查失败则回滚该批。先前批次保留，重新运行会跳过已同步行。命令不修改原文、版本号、发布人或业务更新时间。统计反映扫描期间的结果，切换前应重新预览。

| 结果 | 处理方式 |
| --- | --- |
| `matched`、`filled`、`sql_null` | 已一致、本次已补齐、原列为 SQL 空值。空对象和布尔值 false 按原意保留 |
| `pending`、`concurrent_change` | 等待回填或扫描期间发生并发更新，重新核查 |
| `blank`、`invalid_json`、`not_object` | 空白文本、非法 JSON、数组或标量等非对象，保留原值。JSON 字面值 null 与 SQL 空值分开统计 |
| `duplicate_keys`、`unsupported` | 含重复键（包括嵌套对象）、无法表示的 Unicode 或数值等，不自动覆盖原文 |
| `representation_change`、`mismatch` | 转换会改变应用观察到的类型，或已有新列与原文不同。先查来源和触发器，保留旧读 |

输出仅含计数、租户、版本和运行参数。退出码 0 代表该次检查已就绪。存在未处理行或尚未安装 `0062` 时输出 `ready=false` 并以 1 退出。执行异常也会非零退出，需查看错误信息。命令不自动修正无效配置，尤其不能用空对象批量覆盖审批历史。

## 3. 对照和回退

`WORKFLOW_CONFIG_READ`、`FORM_CONFIG_READ`、`PAGE_CONFIG_READ` 各自支持 `legacy`、`compare`、`jsonb`。默认全为 `legacy`。这三个开关和 `WORKFLOW_SOURCE_LOOKUP` 相互独立。

- 先只将一个分组改为 `compare`，重建服务并核对日志。请求内同时对照，结果仍使用旧值。日志只记录表名、租户和行号。分别检查版本列表摘要、审批节点顺序和处理人。启动检查会拒绝缺列或触发器停用的配置。
- 开关对进程服务的所有租户生效。完成相关租户预检、对照无异常并达到延迟要求后，才将该组切换到 `jsonb`。缺少新值可回退原列。单个租户的 `ready=true` 不能代表全库通过。
- 应用回退只需恢复 `legacy` 并重启。若要撤销结构，先停写、备份和排空连接，再执行 `DATABASE_SCHEMA_MODE=domains python -m alembic downgrade 0061_domain_schemas`。降级删除本次触发器、函数和派生列，保留切换后的原文写入。之后若需恢复 `public`，再执行[分域回退](schema-migration.md#4-回退到-0060)。

## 4. 版本追溯与查询成本

[追溯命令](../../../backend/scripts/config_history.py)适用于 SQLite 和两种 PostgreSQL 布局。每行输出一个版本的时间、发布人 ID、状态、缺失版本数和相邻版本顶层属性的增删改数量。省略具体键和值。流程另计 `form_config` 的变动后合并数量。首版、跳号、重复版本、非法文档或前版不可比较时给出原因，不跨缺口推断差异。它只读取已保存的版本，无法还原没有留存的草稿。

```bash
python -m scripts.config_history --tenant-id 3 --kind workflow --id 18
python -m scripts.config_history --tenant-id 3 --kind form --id 42
python -m scripts.config_history --tenant-id 3 --kind page --id 9
```

[执行计划演练](version-index-probe.sql)只使用临时表。按租户和父 ID 精确选择版本。表单的 `(form_id, version)` 已有唯一索引，按版本反向扫描即可选择最新发布版本。流程批量读取每次最多 300 个去重后的三元组，不再把同一流程所有历史版本取回应用进程。页面仍使用现有唯一索引。
