# 表单与业务数据设计

**设计与实现进度 · 2026-12-13。** 第五批已完成[独立明细试点工具与单据读写](detail-storage.md)。下列长期目标仍包含未实施的约束。尚未迁移现有业务库。

[数据库设计总览](README.md) · [审批与流程](workflow.md) · [现有表单实现](../../architecture/low-code/forms.md)

**一张表单只有一个业务写入位置。** 保留已有物理表和动态记录两条路径。新业务表单优先使用独立物理表。需要按行查询、约束或汇总的明细可选独立子表，简单明细继续随单保存。

本篇使用最终 Schema 名称。先完成[审批来源定位](workflow.md)，[迁移 Schema](schema-migration.md)时只调整表归属。下文新增列、约束、明细拆分和 JSONB 转换分别实施。

## 1. 现状与目标

| 环节 | 当前代码 | 目标变化 |
| --- | --- | --- |
| 建表 | [创建服务](../../../backend/app/services/form_creation.py#L65)将未指定表名的 `dynamic` 新表单转为 `physical_table`，创建和加字段时即可建表补列 | 保留建表能力，集中在配置和迁移阶段，日常读写不执行 DDL |
| 路由 | [存储判定](../../../backend/app/services/form_engine/naming.py#L74)要求有表名且模式为 `physical_table` 或 `business_table`，其余走 `dynamic_records.data` | 现有表名和记录 ID 不变。清查异常映射后，未知模式、物理表缺失或列不匹配时阻止写入 |
| 版本 | [运行时](../../../backend/app/services/form_runtime.py#L75)优先取最新发布快照，无快照时回读字段定义。[物理表响应](../../../backend/app/services/form_engine/physical.py)在启用独立明细后返回真实写入版本，原有表单沿用默认值 | 新写入记录持久化所用发布版本。历史版本无法核实时标记未知，禁止据此假设全部历史记录都来自首版 |
| 明细 | [可编辑表格](../../../backend/app/services/form_control_validation.py#L55)接收 JSON 数组，试点按表单拆表，保留[原数组](../../../backend/app/services/form_engine/physical.py)供兼容查询 | 以字段为单位选择内嵌或独立子表，保留原表单接口的数组结构 |

## 2. 目标逻辑关系

下图以租户 3 的采购申请为例。实线从主表指向引用表，虚线表示服务按配置定位。两条记录路径互斥。

```mermaid
flowchart TD
    T["iam.tenants"] --> F["studio.forms"]
    F --> D["studio.form_fields / form_layouts / form_actions / form_permissions"]
    F --> V["studio.form_versions"]
    F --> N["business.form_code_sequences"]
    F --> B["workflow.workflow_bindings"]
    F -. "按 table_name 定位" .-> M["business.t3_business_purchase"]
    F --> R["business.dynamic_records"]
    M -->|"1 对多"| L["business.mf_d_3_17_42"]
    M -. "单据标识" .-> W["workflow.workflow_instances"]
    R -. "单据标识" .-> W
    W --> A["workflow.workflow_approvals"]
```

- `studio.forms` 保留主键 `id`，租户内 `code` 唯一。增加 `UNIQUE (tenant_id, id)`，字段、版本、流程绑定、流水号和动态记录用 `(tenant_id, form_id)` 复合外键引用。保留字段名在表单内唯一、发布版本号在表单内唯一。已有空租户或跨租户引用先核实归属，未解决前不收紧约束。
- 统一按 `(tenant_id, form_id, record_id)` 识别单据，物理表的 `form_id` 从已验证的表单映射取得。单号用于展示与查找。保留[对象与关系设计](../ontology-relations-redesign.md)所需的稳定 ID 和现有关联校验使用的创建时间，业务编码更正不重建记录。
- 物理表沿用 `t{租户}_business_{编码}`、`t{租户}_analysis_{编码}` 和历史无前缀名称。约束每个租户下一个物理表只绑定一张表单，历史共表需按租户核对字段兼容性。表名由服务生成并校验，schema 固定为 `business`，两个标识符分开引用。禁止以编辑表单配置的方式直接切换存储。

目前本机库和新建库都存在表单编码的全局唯一限制。不同租户使用同一编码前，先完成[唯一性与历史依赖检查](catalog.md)。租户内唯一是目标约束。

## 3. 列、约束与索引

| 用途 | 建议设计 |
| --- | --- |
| 记录基础列 | 物理表保留 `id`、`tenant_id`、`record_status`、`created_by`、`updated_by`、创建修改时间、`deleted_at` 及已有迁移来源列。动态记录保留 `form_id`、`status` 和 `data`。两种路径使用相同的权限和审计服务 |
| 类型 | 数量、日期、开关、单号按语义建普通列。金额按业务精度用 `numeric(p,s)`，接口用十进制处理。现有[小数列](../../../backend/app/services/form_engine/physical.py#L32)为双精度，转换前逐笔核对舍入差异 |
| JSONB 候选 | `forms.config`、`form_fields.ui_config`、`form_versions.snapshot`、`dynamic_records.data`、附件引用及内嵌明细。先验证旧文本、重复键、空值和序列化兼容性。需要原始字节的历史内容保留原文。仅按实测查询增加表达式索引或 GIN |
| 业务索引 | 保留物理表 `(tenant_id, deleted_at, id)` 和动态表 `(tenant_id, form_id, deleted_at, id)`。自动编号沿用 `form_code_sequences` 的租户、表单、字段、周期四列唯一键和原子递增，物理表校验 `(tenant_id, 单号列)` 唯一，软删除后不复用单号 |
| 身份与隔离 | 租户来自已认证上下文。租户数据显式写入非空 `tenant_id`，引用 `iam.tenants.id`，移除默认租户。人员列核实归属后按 `(tenant_id, user_id)` 引用具备对应唯一键的 `iam.users(tenant_id, id)`。每次读写、联表、导出均校验租户 |

## 4. 独立明细如何落表

试点限于已发布的独占物理主表。以租户 3、采购表单 17、明细字段 42 为例，登记信息位于 `studio.form_physical_tables`。子表名由三个数字生成，标签变化不影响行标识。主表继续保存数组供筛选和回退，记录服务核对两侧内容后从子表组装明细。

| 对象 | 键与规则 |
| --- | --- |
| 主表 `business.t3_business_purchase` | `id` 为主键，增加 `UNIQUE (tenant_id, id)`。保留单号、申请人、日期等普通列 |
| 子表 `business.mf_d_3_17_42` | `id` 为稳定行主键。非空 `(tenant_id, parent_id)` 引用主表 `(tenant_id, id)`，物理删除受限。增加正整数 `line_no`、物料、数量、单价及审计和软删除列 |
| 查询和排序 | 全量外键索引 `(tenant_id, parent_id)`。活动行建立 `(tenant_id, parent_id, line_no) WHERE deleted_at IS NULL` 唯一索引。行号仅控制显示顺序，重排时在同一事务中先释放变化行占用的位置，再按行 ID 写回最终顺序 |

**保存与读取。** 锁定主单，校验行权限、明细字段权限及列类型，核对 `row_version`。按稳定行 ID 增改，拒绝其他租户或其他主单的行 ID。删除显式指定，未传字段保持原值。旧客户端缺少行标识时仅开放内嵌模式编辑。子表变更、主单合计重算、版本递增和审计共用一次事务。列表分批载入明细，对外返回前按权限裁剪数值与行 ID。当前权限以主单和整个明细字段为单位。软删主单后所有明细随主单不可见。

## 5. 发布、审批与变更

- **发布版本。** `schema_version` 记录最近一次内容写入所用的表单发布版本，`row_version` 是单据内容的并发版本，从 1 开始。旧表单先建立可追溯的发布基线。新增列先允许为空，通过校验和回填再收紧约束。归档字段保留历史列。类型不兼容时建新列、验证转换再切换。恢复旧设计生成新发布版本。
- **提交审批。** 沿用[现有提交事务](../../../backend/app/api/forms.py#L1458)。锁主单并核验内容版本和审批状态，按固定顺序读取有效明细。用 `workflow_instances.form_data` 冻结主从值，实例保留 `workflow_version`，`workflow_state` 保存 `source_schema_version`、`source_row_version` 与 `source_detail_row_ids`。创建实例、待办、更新单据状态和写审计一起提交。审批中所有入口禁止改动已提交内容。再次提交生成新实例，历史回看按提交快照和当前可见权限逐级裁剪。

## 6. 迁移验收与回滚

1. **先验证路由。** 清点表单、物理表、列和索引，逐项核对租户、重名及业务引用。先改 ORM、[表结构探测](../../../backend/app/services/form_engine/physical.py#L99)、[编号 SQL](../../../backend/app/services/form_engine/sequences.py#L72)及所有原生查询，兼容现有与目标 schema。隔离环境验证后单独迁移 schema，保持记录 ID、序列和时间戳。SQLite 回归沿用无 schema 路径。
2. **分表单转换。** JSONB 转换与明细拆表分批进行。短暂停止试点表单写入，避开未结审批。按原数组顺序回填，保存原记录、字段、数组序号到行 ID 的映射，重复执行复用原行。非法数据单列报告，禁止静默跳过。验收通过才切换已发布映射，保留旧列和旧版读取能力。
3. **验收。** 按租户、表单对比记录 ID、有效和已删数量、明细顺序与内容、金额汇总、关联和审批快照，差异应为零。测试同号跨租户、越权明细、两人并发编辑、重复提交、审批中修改、写入中途失败回滚以及编码连续性。用代表性数据核验主单分页和批量明细查询计划。
4. **回滚。** 切换前失败仍读旧列。切换后有新写入时先停写，按行号重组当前明细并反向同步至旧格式，保留行 ID 映射、删除历史及新审批快照。核对一致后再切回兼容版本。若旧格式无法无损表达，保持停写并修复转换。schema 迁移独立逆向演练，验证旧代码可定位表和序列后才恢复服务。

## 7. 明细试点评估

在 `backend/` 使用已有数据库连接执行[只读检查](../../../backend/scripts/assess_form_details.py)。SQLite 要指定已有文件。PostgreSQL 使用当前布局的表名，分域环境设 `DATABASE_SCHEMA_MODE=domains`。命令需要唯一租户和表单，禁止根据当前草稿推断历史结构。

```bash
python -m scripts.assess_form_details --tenant-id 3 --form-id 42 --batch-size 200
```

按最新发布或启用版本的字段 ID 统计内嵌可编辑表格。有效和软删除主单分开计数，报告非空数组、缺失值、明细总行数、单表峰值与格式问题。数组元素总数包含不符合字段规则的行。只输出汇总，不读取其他租户的数据，不自动建表或修改记录。

- `requires_physical_parent` 提示当前使用共享记录表，需先评估独立物理主表。
- `no_editable_tables` 表示已发布版本没有可编辑明细，无需按该设计拆分。
- `review_invalid_records` 提示存在格式或校验问题，需先核对源数据。未列出阻碍项时仍需实测查询收益、明细权限及客户端兼容性。

[采购示例](form-detail-probe.sql)只用临时表和合成数据，结束后回滚。在仓库根目录执行 `psql -X -v ON_ERROR_STOP=1 -f docs/design/database/form-detail-probe.sql`，检查数组顺序与金额、跨租户外键、行号复用、软删除、事务失败和审批快照。当前业务单据仍按原方式保存，尚未选择真实表单拆分。
