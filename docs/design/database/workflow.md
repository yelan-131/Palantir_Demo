# 审批实例与业务单据的关联

**0.3.28 第一批实现，现有 PostgreSQL 库尚未迁移。** [迁移 0058](../../../backend/alembic/versions/0058_workflow_source_keys.py) 在 `public.workflow_instances` 增加来源列，并为实例和审批记录建索引。表名保持不变，迁入 `workflow` Schema 和转换 JSONB 留待后续。见[数据库总体设计](README.md)。

原保护逻辑每次修改或删除单据都加载租户内全部在途实例，再逐条查流程版本。[新逻辑](../../../backend/app/services/workflow_sources.py)在一次查询中取回实例和固定版本。核对来源后可以进一步按单据筛选，保留历史未回填实例的检查。该查询只改变编辑与删除保护的候选范围，提交与审批回写继续验证最新轮次。

从 `0062` 起，定义、版本和运行状态可额外同步到 JSONB。写入、审批执行和保护判断继续使用原列，实例列表按固定版本精确查询，详见[配置迁移](config-documents.md)。

## 1. 当前关系与目标关系

现有外键见[关系模型](../../../backend/app/models/relational.py#L1166)。实线表示已有外键关联，虚线表示按版本号或来源标识解析的逻辑关联。图中的“单据”可以是表单独立表的一行，也可以是 `dynamic_records` 的一行。

```mermaid
erDiagram
    forms ||--o{ workflow_bindings : form_id
    workflow_defs ||--o{ workflow_bindings : workflow_id
    workflow_defs ||--o{ workflow_def_versions : workflow_id
    workflow_defs ||--o{ workflow_instances : workflow_id
    workflow_def_versions |o..o{ workflow_instances : "workflow_id + workflow_version"
    workflow_instances ||--o{ workflow_approvals : instance_id
    forms |o..o{ workflow_instances : "form_id"
    source_record |o..o{ workflow_instances : "tenant_id + form_id + record_id"
```

| 实例字段 | 0057 | 0058 |
| --- | --- | --- |
| `tenant_id` | 实例所属租户 | 新实例必须有租户，按当前登录身份确定。历史空值需核查，禁止补默认租户 |
| `form_id` | 见 `workflow_state.variables.form_id` | 新增可空 `INTEGER`，关联同租户的表单 |
| `record_id` | 见 `variables.record_id` 或 `workflow_state.resource_id` | 新增可空 `INTEGER`，使用该表单当前存储的记录主键 |
| `workflow_id`、`workflow_version` | 启动时固定定义与版本 | 保留。发布新版不能改变在途实例的执行路径 |
| `form_data`、`workflow_state` | JSON 文本，分别保存业务快照与流程运行状态 | 本轮保留原格式与路由信息。后续按读写兼容性分批转 JSONB |

新增约束 `CHECK (record_id IS NULL OR form_id IS NOT NULL)`。来源由服务层按租户校验。不同物理表可能都有第 22 行，不能把 `record_id` 统一外键指向 `dynamic_records.id`。本轮不增加级联删除，不改变历史审批的保留策略。

后续支持[主表和明细](forms.md)时，提交事务一并保存主表与明细快照。设计上用 `source_schema_version` 标记表单发布版本，用 `source_row_version` 标记提交时的单据行版本，分别与流程版本区分。展示审批快照时逐级裁剪明细字段。

## 2. 来源写入规则

| 入口 | 两列的值 | 业务约束 |
| --- | --- | --- |
| [表单自动触发](../../../backend/app/services/records.py#L145)及[申请提交](../../../backend/app/api/forms.py#L1458) | 写入服务端已校验的表单 ID 和记录 ID | 统一走 [`_start_form_workflows`](../../../backend/app/services/form_workflow_start.py#L24)。普通绑定可启动多个流程，申请提交须恰好启动一个 |
| [料号申请](../../../backend/app/api/material_applications.py#L132) | 同上 | 保留 `manual_submit`、专用域、已发布版本及有效审批人校验。只允许处理最新提交 |
| [手动启动](../../../backend/app/api/workflow.py#L302)并关联记录 | 写入校验后的表单 ID 和记录 ID | 优先取 `variables.record_id`，缺失时使用 `resource_id`。两者冲突时拒绝，必须有明确可读的表单与记录。受管审批仍须从业务入口发起 |
| 手动启动仅引用表单 | 写入表单 ID，记录列为空 | 校验表单可见性。声明 `dynamic_record` 的请求必须提供记录 |
| 独立流程或其他资源 | 两列均为空 | 保留原有资源类型及资源 ID。其他资源的 ID 不用作单据 ID |

**事务边界。** 申请提交时在同一会话中锁定单据、校验状态、创建实例和待办、更新单据及写入提交审计，最后统一提交。审批回写按单据、实例的顺序取锁，重新校验节点、轮次、处理人和最新提交，再更新审批、单据、站内通知及审计。由[最外层调用方](../../../backend/app/api/workflow.py#L799)提交，异常时整笔回滚。一般表单与[料号申请](../../../backend/app/services/material_workflow.py#L45)仍用各自的提交事件确认最新轮次，不能仅取最大实例 ID。

## 3. 查询和索引

| 目标索引 | 键与范围 | 作用 |
| --- | --- | --- |
| `ix_workflow_instances_source_status` | `(tenant_id, record_id, form_id, status)`，普通非唯一索引 | 已实现。把记录 ID 放在表单 ID 前，使仅限定租户和空记录 ID 的历史分支也能使用索引。允许重提和多个流程 |
| `ix_workflow_instances_open_source` | `(tenant_id, form_id, record_id)`，限定 `status IN ('pending', 'in_progress')` | 备选，替代上一项。只在生产查询固定状态谓词、计划可利用索引且写入或空间收益明确时采用 |
| `ix_workflow_approvals_instance_id_id` | `(instance_id, id)` | [审批详情](../../../backend/app/api/workflow.py#L514)按实例取记录并排序。先验证实例所属租户，审批表自身没有租户列 |

候选查询按租户、表单、记录和上述两个状态过滤。在同一查询中关联同租户的流程定义，按实例固定版本左连接版本快照。沿用现有保护逻辑的快照优先、缺失时取定义的规则，核对 `domainCode = form-approval:{form_id}` 以及原 `variables.form_id` 和 `variables.record_id`。仅由 `resource_id` 推导出的关联不会新增编辑限制。命中受管审批时返回 409。普通关联流程和料号专用流程沿用各自规则。

两个实例索引只选其一。现有的 `(tenant_id, status, id)` 仍服务租户内列表。选择原因见[隔离验证结果](verification.md)及 [PostgreSQL 部分索引谓词规则](https://www.postgresql.org/docs/16/indexes-partial.html)。

[可操作状态集合](../../../backend/app/services/workflow_views.py#L12)还包括 `running`、`processing`。本轮保持编辑保护原有的两个状态，避免改变其他业务条件。收件箱、全量历史查询需分别验证。通过[隔离探针](workflow-probe.sql)检查候选选择，再用后端实际参数化查询核对执行计划，尤其是重复执行后是否仍能利用部分索引。

## 4. 发布与回滚

后端环境变量 `WORKFLOW_SOURCE_LOOKUP` 控制读路径，修改后重建或重启相应后端进程让配置生效。该设置对整个进程生效，切换前要核对它服务的所有租户。

| 模式 | 读取范围与判定 |
| --- | --- |
| `legacy` | 只读原状态和配置。保留按租户、按版本的联查。PostgreSQL 会话检测不到两列时自动走此路径 |
| `compare`（默认） | 同一条查询取回原状态和新列。仍按原状态判断。已填的记录 ID 与原判定冲突时写入 `Workflow source mismatch` 警告，仅包含租户、实例、表单和记录 ID |
| `compatible` | 按租户和单据定位，同时用 `UNION ALL` 补查本租户 `record_id IS NULL` 且状态文本非空的实例。两个分支共享快照且不重叠，均验证原业务条件 |

**1. 扩展结构。** 先在可恢复副本验证升级。确认已备份，预估建索引和约束的写入阻塞，选择维护窗口。迁移创建普通索引，未使用并发建索引。旧 SQLite 开发库启动时补列和索引。PostgreSQL 在 `backend/` 内使用目标环境连接执行以下命令。

```sh
python -m alembic current
python -m alembic upgrade 0058_workflow_source_keys
python -m alembic current
```

**2. 验证双写。** 两个创建入口均使用同一份校验结果填充来源和原状态。所有模式都在列可用时双写，节点推进不改来源。新会话首次需要来源列时检查 PostgreSQL 目录并缓存到会话结束。旧进程退出后再补查增量。新库的初始迁移会创建当前 ORM 结构，按实际列判断兼容性。

**3. 核对和回填。** 在 `backend/` 运行[回填工具](../../../backend/scripts/backfill_workflow_sources.py)。默认只读，可先检查所有租户。写入须指定单个正整数租户 ID。以下命令使用环境中已核准的 `TENANT_ID`。

```sh
python scripts/backfill_workflow_sources.py --dry-run
python scripts/backfill_workflow_sources.py --tenant-id "$TENANT_ID" --batch-size 200 --dry-run
# 仅在确认目标库、待写入数量和跳过原因后执行
python scripts/backfill_workflow_sources.py --tenant-id "$TENANT_ID" --batch-size 200 --apply
python scripts/backfill_workflow_sources.py --tenant-id "$TENANT_ID" --dry-run
```

- 只扫描两列均空的行，先处理在途实例，再处理其他状态。按实例 ID 分批提交，批大小 1 至 1000。仅更新租户、流程、状态文本、状态和空来源条件仍匹配的行。保留原更新时间，竞争更新留到下次核对。中断后可重跑，已提交行会自动跳过。
- `eligible` 为已核实的完整关联数量，`updated` 为已写入数量。只有表单、独立流程、外部资源和异常按原因分别统计。历史仅有表单时保留原状态和空来源列。已部分填充的行留给人工核查。
- 仅接受正整数或规范十进制整数字符串。核对表单、租户和真实记录。旧记录仅有 `dynamic_record` 资源 ID 时，要求共享表记录和同租户流程绑定共同印证。
- 旧版物理化可能改变记录主键。[当前脚本](../../../scripts/materialize_business_forms.py)保留原 ID。涉及 `source_dynamic_record_id` 映射或同号歧义时跳过。若需改号，单独核对旧路由、提交审计与回写逻辑。
- 无效 JSON、租户不符、来源冲突、记录丢失或已删除等异常仅输出租户、实例编号及原因。禁止按猜测的来源回写。

**4. 对照并切换。** 在项目根目录使用指向已升级副本的只读连接运行[来源检查](workflow-source-check.sql)。

```sh
psql -X -v ON_ERROR_STOP=1 --dbname="$READONLY_DB" -f docs/design/database/workflow-source-check.sql
```

`fallback_rows` 包含合法的独立流程和仅表单实例，数量影响查询成本。逐项解释 `check_*` 和空租户，要求 `managed_key_conflicts` 为零。对照模式只检查实际访问的单据，不能替代存量核对。若已有非空来源指向错误记录，`compatible` 可能漏拦旧单据。所有在途来源可解释、新旧结果一致、旧写入进程已退出并完成负载验收后，再显式切至 `compatible`。

**5. 回滚。** 出现漏拦、误拦、越权或延迟回退时切至 `legacy`，保留双写及新增列。若应用也回退到旧写法，恢复时重新补查增量。结构降级会移除新增列及索引，只在停写、备份并确认无依赖后单独执行。原审批状态和审批历史继续保留。

## 5. 验收

- **权限。** 不同租户、同租户不同表单的相同记录号互不影响。沿用[审批读取权限](../../../backend/app/api/workflow.py#L328)，普通用户同时满足当前记录和历史快照的数据范围，返回字段经过权限裁剪。独立流程保留参与者与管理员范围。
- **正确性。** 覆盖两种存储、仅表单、独立流程、料号驳回重提、并行绑定、版本升级、并发点击和注入失败回滚。旧轮次不能回写新申请。回填可重复执行，中断恢复后计数一致。
- **性能。** 固定目标单据及对应流程数量，增加同租户无关流程。对比命中和未命中时的 SQL 次数、返回行数、缓冲区读取和接口 P95。查询次数不随无关流程数量增长。隔离测试结果仅用于验证设计。
- **测试入口。** 扩展 [表单审批](../../../backend/tests/test_business_form_approvals.py)、[手动来源](../../../backend/tests/test_workflow_start_source.py)、[料号全流程](../../../backend/tests/test_material_workflow.py)和[统一收件箱](../../../backend/tests/test_unified_workflow_inbox.py)，并在独立 PostgreSQL 库补测并发、升级及回退。
