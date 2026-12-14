# 业务单据的独立明细表

2026-12-13 · 0.3.28 开发草稿 · [数据库设计](README.md) · [验证范围](verification.md)

## 适用场景

在采购申请中，同一物料可能分两次到货，两行的物料和数量甚至完全一样。行编号能区分两批到货，行号只表示显示位置。需要逐行汇总、追溯或关联时，可为这类单据启用子表。仅随单展示的简单明细可保留原数组，避免额外存储和写入。

试点以一张已发布的物理表单为单位，处理其全部有效 `editable-table` 字段。SQLite、普通 `public` 布局、共享 `dynamic_records` 以及未启用的物理表单继续使用原路径。没有内置采购单、销售订单或特定租户 ID 白名单。专用业务接口、外部同步和旧客户端若不能提供单据版本及明细行编号，应在适配后再切换对应表单。

## 保存与查询

以租户 3、采购表单 17、明细字段 42 为例。所有对象仍位于同一 PostgreSQL 数据库。

| 位置 | 数据和约束 |
| --- | --- |
| `studio.form_physical_tables` | 一行登记主表、启用时的发布版本、字段 ID、名称及列定义。状态为 `detail_v1` 或 `detail_paused`。运行时自行生成子表名 |
| `business.t3_business_purchase` | 主键和业务列保持不变，增加租户与 ID 的唯一索引、内容版本 `mf_row_version`、表单版本 `mf_schema_version`。历史单据以启用时的发布版本为迁移基线，无法由此还原创建时的版本 |
| `business.mf_d_3_17_42` | 稳定主键 `id`、租户、主单 ID、顺序、原行 JSONB、操作者和时间。租户与主单组成外键，禁止跨租户或脱离主单。有效行号从 1 连续排列。删除行保留 `deleted_at` |
| 明细类型列 | 根据字段设置生成 `v_*` 列，支持文本、数值、布尔值。可用 `v_qty` 等列做受控汇总。可选数字或布尔列的空字符串在类型列中为 NULL，在行内容中仍保留原值 |
| `workflow.workflow_instances` | `form_data` 保存提交时的业务值，`workflow_state` 保存 `source_row_version`、`source_schema_version` 和 `source_detail_row_ids`。驳回重提创建新实例 |

[记录服务](../../../backend/app/services/records.py)在一笔事务中保存主单、子行、兼容数组与审计。主表数组供旧查询和暂停使用。主单页按明细字段批量读取子行，同一页每个明细字段一次查询。读取时按顺序核对数组和主单版本，遇到不一致会拒绝返回混合内容。业务统计需要联查同租户的主单，只统计主单和明细均未删除的行，按实际用户权限筛选。直接操作 SQL 不能替代业务授权。

编辑权限沿用主单和整个明细字段，隐藏、脱敏字段不返回行标识。明细列校验键名、类型及必填条件。当前没有单独的明细列授权，若单价等列需要单独授权，应先拆分可见范围或延后启用。修改字段标签可以正常发布。增删明细字段、改字段编号或名称、变更列编码或类型需单独迁移。

## 接口示例

GET 返回 `row_version: 7`，原明细编号依次为 90、91。下列 PUT 保留并修改 91，删除 90，新增一行。行标识按字段和数组位置单独传递，业务数据中无需增加系统字段。

```json
{
  "expected_row_version": 7,
  "data": {
    "lines": [{"sku": "A", "qty": 3}, {"sku": "B", "qty": 8}]
  },
  "detail_row_ids": {"lines": [91, null]},
  "deleted_detail_row_ids": {"lines": [90]}
}
```

- 新建时由服务生成行编号。部分更新省略未修改的明细。保留行按编号合并旧值，省略的列不变，需要清空可选列时显式提交 null。每个旧行编号必须在保留或删除列表中恰好出现一次，清空时提交空数组和全部删除编号。
- 编辑、提交审批的请求体及删除的查询参数携带 `expected_row_version`。版本落后或缺失返回 409，客户端需重新读取并核对差异。状态流转保持内容版本，重新保存内容会递增版本。
- 不可见明细不能通过提交编号绕过权限。在途审批阻止编辑、删除和存储模式切换。审批回看按当前权限过滤历史值及历史行编号。

## 预演、启用与暂停

先备份并在可恢复副本中核对。使用 PostgreSQL 16、[分域授权](schema-migration.md)、[0062](config-documents.md) 和拥有目标表的设计账号。在 `backend/` 执行，连接参数由已有环境提供。仅给维护进程设置 `FORM_DDL_ENABLED=true`。示例中的 3 和 17 需替换为同一租户下的真实对象编号。

```bash
export DATABASE_SCHEMA_MODE=domains
export FORM_DDL_ENABLED=true
python -m scripts.assess_form_details --tenant-id 3 --form-id 17
python -m scripts.manage_form_details --tenant-id 3 --form-id 17 --batch-size 200
```

[管理命令](../../../backend/scripts/manage_form_details.py)默认只读。核对 `active`、`deleted`、`fields` 和 `detail_rows`，后者包括已删除主单的原数组行数。确认没有共享主表、跨租户记录、未结审批、非法历史数据或列名冲突。选择维护窗口，暂停相关写入并确保所有写入端都已更新。执行会锁定目标表和相关登记、发布和流程表，其他表单的发布和审批也可能等待。批量参数控制预检内存，每次启用仍是单个事务。

```bash
python -m scripts.manage_form_details --tenant-id 3 --form-id 17 --apply
python -m scripts.manage_form_details --tenant-id 3 --form-id 17
```

核对前后计数与金额，使用运行账号验证列表、编辑、提交、审批与受限角色。重复执行同方向的命令会重新校验，已生效时返回 `changed=false`。启用中断时事务回滚。遇到两侧差异先保留现场，核查来源，不要直接覆盖任一侧。

暂停前也需停止写入，确认没有在途审批，再分别预演和执行。

```bash
python -m scripts.manage_form_details --tenant-id 3 --form-id 17 --revert
python -m scripts.manage_form_details --tenant-id 3 --form-id 17 --revert --apply
```

暂停后主表按旧协议读取数组，版本列改名保留，子表、已删除行和审批历史均保留。重新启用时再次检查投影，成功后抬高单据版本使旧编辑页失效。暂停期间新建的主单由数据库将暂停版本标记为零。恢复时仅给这些新单补建子行，原主单仍保留行身份。若暂停期间改动了已有单据的数组，工具会拒绝自动覆盖，需要先人工核对差异和行身份。暂停不会删除子表。回退至 `0060` 前还需对这些额外对象单独归档及演练，禁止直接删除历史或级联降级。
