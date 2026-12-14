# 旧库结构与表单租户隔离

2026-12-13 · 0.3.28 开发草稿 · [分域设计](README.md) · [只读核对](tenant-preflight.sql) · [测试结果](verification.md)

第二批代码包含两个连续的 PostgreSQL 迁移。现有业务库仍为 `0057`。本次只在独立测试环境执行升级、回退和物理化。所有正式业务表仍使用 `public`。如需切换到第三批的 `0061`，请在本页操作完成后另按[分域迁移手册](schema-migration.md)执行。

## 1. 先确认旧安装的差异

在项目根目录使用只读连接。第一条核查固定表与物理表映射，第二条检查空值、租户归属、编码、表名和外键。脚本只输出计数、结构和异常表名。大表扫描应在低峰期或副本上运行。

```sh
psql -X -v ON_ERROR_STOP=1 --dbname="$READONLY_DB" -f docs/design/database/preflight.sql
psql -X -v ON_ERROR_STOP=1 --dbname="$READONLY_DB" -f docs/design/database/tenant-preflight.sql
```

| 检查项 | 本机 0057 只读结果 | 处理原则 |
| --- | --- | --- |
| 缺少固定表 | 6 张制造业务表和 1 张确认令牌表 | 确认历史上是否已存放数据。若有丢失，先从可验证的备份恢复。迁移只能创建空表 |
| 时间戳 | 19 张表允许空时间，现有 38 列均无空值 | 有空值时停下查证，避免误写历史时间 |
| 租户配置 | `config` 有 1 个 SQL NULL，`limits` 无空值 | 依据[平台现有语义](../../../backend/app/api/platform.py#L217)将 SQL NULL 视为空对象，保留现有配置和原更新时间 |
| 平台设置 | `system_settings.value` 已是 JSONB，转换风险计数为 0 | 对 JSON 旧列检查重复键和 JSONB 可转换性，不改其他配置和流程快照 |
| 表单 | 85 张，全部属于有效租户。未发现租户内重码、物理表重绑、名称规范化冲突或引用全局编码的外键 | 分别处理孤立表单、重码、同名表及跨租户引用，不自动分配租户 |
| 来源关系 | 16 张引用表的非空 `form_id` 均能关联同租户表单 | `0058` 后增加对流程来源的检查。未填来源还要执行[审批对照](workflow.md) |

## 2. 迁移行为

[0059_restore_baseline](../../../backend/alembic/versions/0059_restore_baseline.py) 补齐 `warehouses`、`inventory`、`shipments`、`bom`、`process_routes`、`operations`、`ai_confirmation_tokens` 及对应索引，按现有模型统一非空约束和平台设置类型。已有表的业务记录原地保留。只有平台设置从 JSON 转为 JSONB，转换可能改变对象键顺序和格式。若出现重复键、无法转换的值、缺失时间戳或不兼容的依赖，整个迁移事务失败。

[0060_form_tenant_keys](../../../backend/alembic/versions/0060_form_tenant_keys.py) 先校验租户、表名和替代索引，然后才移除旧全局唯一。支持旧约束 `forms_code_key` 和旧独立索引 `ix_forms_code`，遇到未知单列唯一索引或引用单列编码的外键会停止，禁止连带删除依赖。

| 规则 | 数据库和服务行为 |
| --- | --- |
| 表单编码 | `tenant_id` 非空、外键关联租户。`(tenant_id, code)` 唯一。不同租户可各自拥有一个 `order` |
| 物理表名 | `(tenant_id, table_name)` 唯一。无表名的动态表单可以有多张。PostgreSQL 检查 63 字节上限和已有租户前缀。新建、复制与修改绑定时检查实际对象及已登记表名 |
| 历史共表 | 保留不同租户已登记的同名无前缀表，按行租户判断访问。自动建表和维护工具拒绝抢占已有表或改动共用列。迁移到业务 Schema 前仍需单独核对这些映射 |
| 权限 | 先核实表单属于当前租户，再判断管理员、角色编码和字段权限。权限模拟也使用此规则 |
| SQLite | 新库使用当前 ORM，保留 JSON 类型。旧文件继续走本地启动兼容逻辑，不执行以上 PostgreSQL DDL，不自动重建旧约束 |

## 3. 升级顺序和回退

先在备份恢复出的隔离副本完成预检和业务验收。正式操作需安排维护窗口，暂停写入及旧版维护进程，备份数据库和文件，记录原始表结构与映射。结构变更需要锁表，配置类型转换可能重写表。以下命令在配置好目标 PostgreSQL 连接的 `backend/` 下分步执行。

```sh
python -m alembic current
python -m alembic upgrade 0058_workflow_source_keys
python -m alembic upgrade 0059_restore_baseline
python -m alembic upgrade 0060_form_tenant_keys
python -m alembic current
```

- 审批读路径继续使用 `compare`。历史回填、核对、切换独立进行。确认令牌的数据库存储仍受原有配置控制，未默认开启。
- 再次运行两个只读脚本，核对缺表、空值、表单记录数、绑定和外键。验收两个租户创建同码表单、编辑和审批、权限模拟、看板过滤与已有记录读取。只读预检没有覆盖所有业务含义。
- 回退 `0060` 前必须停写并核对 `global_rollback_conflicts`。为零时可用 `python -m alembic downgrade 0059_restore_baseline` 恢复等价的全局唯一索引，保留租户外键。已有跨租户重码时会拒绝回退，须先由业务方确认编码及引用的处理方案。
- `0059` 是基线修复。降级不删表、不清空已补齐的配置、不放宽时间约束，也不恢复 JSON 原文格式。需要精确恢复原结构与内容时使用迁移前备份，并核对新增数据。

## 4. 日常维护命令

以下五个脚本都必须指定一个正整数租户 ID，默认只预览。确认目标和写入范围后才可追加 `--apply`。预览展示候选，不能替代备份或完整的行级差异检查。示例在仓库根目录执行。

```sh
python scripts/normalize_business_form_fields.py --tenant-id "$TENANT_ID"
python scripts/materialize_business_forms.py --tenant-id "$TENANT_ID"
python scripts/repair_business_interaction_forms.py --tenant-id "$TENANT_ID"
python scripts/repair_dashboard_forms.py --tenant-id "$TENANT_ID"
python scripts/repair_config_text_encoding.py --tenant-id "$TENANT_ID" --form-id "$FORM_ID"
```

- 字段规范化会更新列和对应的配置、布局与版本。表归属不唯一、含其他租户的行或新旧列有冲突值时停止。编码修复的特殊标签替换需明确指定表单。
- 业务与看板修复用于演示配置，可能覆写设计和布局。只处理未绑定物理表的动态表单。看板已有记录时不再按行号替换为样例值。
- 物理化前暂停记录写入，先核实历史审批。新表保留记录 ID 和提交时间，序列越过软删除记录，原动态行继续保留。旧版已改号的历史表不能套用此假设。该命令不会归档旧表或重新绑定已有物理表。
- [SQLite 全库导入](../../../scripts/sync_sqlite_to_postgres.py)属于不同的操作。导入前检查表单归属和审批关联，允许独立流程与尚未回填的来源。该工具沿用原有覆盖式导入语义，必须指定 `--dry-run` 才是预演，正式导入会清空目标表。它不属于本次结构升级步骤。
