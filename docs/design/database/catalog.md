# 表归属与现有库差异

**设计基线，2026-12-13。** [总体设计](README.md) · [只读预检](preflight.sql) · [隔离验证](verification.md)

## 1. 固定表清单

以第一批改造前 PostgreSQL 16.15 空库升级至 `0057_audit_execution_source` 的结果为清单基线。新建库含 106 张 [ORM 定义表](../../../backend/app/models/relational.py)、4 张仅由迁移创建的表和 1 张版本表。本机库与同版本新建库实际结构仍有差异。`0058` 至 `0060` 未改变新建库的固定表清单，第二批修复见[旧库结构与租户升级](tenant-upgrade.md)。已核对的业务库仍使用 `public`。目标 Schema 列对应[可选迁移 0061](schema-migration.md)的实际归属。

| 目标 Schema | 新建库固定表 | 本机对应表 | 管理边界 |
| --- | ---: | ---: | --- |
| `iam` 租户与身份 | 14 | 14 | 账号、组织、登录与授权。`tenants` 本身是租户根。 |
| `system` 平台运行 | 4 | 4 | 平台参数、规则、定时任务、站内通知。站内通知也由非审批业务使用。 |
| `studio` 应用与表单设计 | 22 | 22 | 应用装配、页面版本、表单配置与旧版模型。三个 `form_physical_*` 仅按迁移历史归属，待核实使用情况。 |
| `business` 单据与制造业务 | 25 | 19 | 含制造业固定表、共享记录表和单据编号。下面另计运行时生成的物理表。 |
| `workflow` 审批与流程 | 5 | 5 | 绑定归流程模块。审批人通过实例关联租户。 |
| `ontology` 对象与关系 | 13 | 13 | 保存对象定义、字段映射、规则与手工连线。对象值来自授权的业务记录。 |
| `integration` 数据接入 | 8 | 8 | 外部连接、元数据、质量规则、同步配置和每次执行回执。 |
| `analytics` 分析与报表 | 4 | 4 | 共享指标、报表定义和快照。使用来源表单的授权范围。 |
| `knowledge` 知识资产 | 5 | 5 | 文档元数据、正文、分块及关联。文件内容按存储键定位。 |
| `ai` AI 运行与设置 | 9 | 8 | 对话、执行、工具和确认。启用确认持久化前须检查相应表是否可用。 |
| `audit` 操作审计 | 1 | 1 | 操作与申请事件。当前申请状态读取依赖事件历史，不能任意转移到冷存储。 |
| **合计** | **110** | **103** | 不含版本表、运行时生成表、未归属表 |

- **租户与身份 `iam`**　`tenants`、`tenant_domains`、`tenant_invites`、`tenant_exports`、`users`、`user_sessions`、`org_units`、`user_org_memberships`、`roles`、`user_roles`、`role_permissions`、`password_history`、`password_reset_tokens`、`oidc_states`。
- **平台运行 `system`**　`system_settings`、`scheduled_jobs`、`rules`、`notifications`。
- **应用与表单设计 `studio`**　`applications`、`application_roles`、`application_menus`、`application_menu_nodes`、`application_forms`、`component_pages`、`component_page_versions`、`forms`、`form_fields`、`form_layouts`、`form_actions`、`form_permissions`、`form_versions`、`meta_models`、`meta_fields`、`meta_relations`、`menu_items`、`model_versions`、`page_configs`、`form_physical_tables`、`form_physical_fields`、`form_physical_migrations`。
- **单据与制造业务 `business`**　`dynamic_records`、`form_code_sequences`、`factories`、`workshops`、`production_lines`、`equipment`、`sensors`、`sensor_readings`、`products`、`materials`、`bom`、`process_routes`、`sales_orders`、`work_orders`、`operations`、`suppliers`、`customers`、`warehouses`、`inventory`、`shipments`、`inspections`、`defects`、`spc_points`、`capa`、`workers`。
- **审批与流程 `workflow`**　`workflow_bindings`、`workflow_defs`、`workflow_def_versions`、`workflow_instances`、`workflow_approvals`。
- **对象与关系 `ontology`**　`ontology_objects`、`ontology_fields`、`ontology_relations`、`ontology_object_sources`、`ontology_source_properties`、`ontology_record_metadata`、`ontology_relation_rules`、`ontology_links`、`ontology_mappings`、`ontology_mapping_layouts`、`ontology_candidates`、`ontology_versions`、`ontology_publish_logs`。
- **数据接入 `integration`**　`data_sources`、`data_source_metadata`、`data_source_sync_status`、`mapped_form_sync_bindings`、`mapped_form_sync_runs`、`pipelines`、`pipeline_runs`、`data_quality_rules`。
- **分析与报表 `analytics`**　`analytics_shared_metrics`、`analytics_shared_metric_versions`、`reports`、`report_snapshots`。
- **知识资产 `knowledge`**　`knowledge_documents`、`knowledge_chunks`、`knowledge_ingestion_jobs`、`knowledge_extraction_results`、`knowledge_object_links`。
- **AI 运行与设置 `ai`**　`ai_agent_skill_definitions`、`ai_agent_tool_definitions`、`ai_conversations`、`ai_messages`、`ai_agent_runs`、`ai_drafts`、`ai_tool_calls`、`ai_memory_entries`、`ai_confirmation_tokens`。
- **操作审计 `audit`**　`audit_logs`。

`public.alembic_version` 继续留在原位。新增固定表应同步更新[预检脚本](preflight.sql)及本清单，按一个表一个负责模块校验。不能仅按 ORM 枚举，参见 [0029 的三张物理化管理表](../../../backend/alembic/versions/0029_form_physical_tables.py)和 [0032 的质量规则表](../../../backend/alembic/versions/0032_data_quality_rules.py)。

## 2. 运行时表如何归属

本机 85 个表单中，6 个使用共享表 `dynamic_records`，另 79 个表单各有独立表，含 3 个草稿。按启用的存储模式和 `forms.table_name` 关联数据库目录。表名只用于校验，不能用于推断所有者。新表名保留租户前缀，历史名称原样保留。

| 本机物理表规则 | 张数 | 目标 Schema |
| --- | ---: | --- |
| `t<租户ID>_business_<编码>` | 50 | `business` |
| `business_<编码>` | 10 | `business` |
| `analysis_<编码>` | 19 | `business` |

新增的 `t<租户ID>_analysis_<编码>` 也按表单物理表处理。分析页面读取的业务事实仍来自业务记录。不能将分析表单的存储表当作已经汇总好的事实表。

**184 张表的核对结果**为 103 张已归属固定表、79 张物理表、1 张迁移版本表和 1 张未归属的历史审计备份表。该备份表原地保留，不加入业务查询和自动迁移，单独核实保留期、访问权限及恢复用途。已登记物理表的系统列和基础索引键序全部通过本次预检，尚未核对业务行内容。

## 3. 上线前必须解释的差异

| 发现 | 后续处理 |
| --- | --- |
| 本机缺少 `bom`、`process_routes`、`operations`、`warehouses`、`inventory`、`shipments`、`ai_confirmation_tokens` | 分别核对模块启用状态、历史结构和是否应有数据。确认需要后，用独立的兼容迁移补齐缺失结构或按恢复流程找回历史数据。空表不能替代丢失的数据。 |
| 两个库都存在 `forms.code` 全局唯一和 `(tenant_id, code)` 租户内唯一 | 本机为唯一约束 `forms_code_key`，新建库为独立唯一索引 `ix_forms_code`。全局约束会禁止不同租户使用相同编码。见 [0006](../../../backend/alembic/versions/0006_platform_forms.py#L183) 和 [0020](../../../backend/alembic/versions/0020_tenant_onboarding.py#L105)。 |
| 本机的应用编码、用户名、角色名及部分知识库和 AI 标识也有附加全局唯一限制 | 区分全局公共标识和租户私有标识。复核登录、外部链接、知识引用、缓存键、导入与第三方接口的查找范围，再逐项决定。平台设置键和租户 slug 等仍需全局唯一。 |
| `system_settings.value` 本机为 JSONB，新建库为 JSON。20 张共有固定表存在列类型或可空性差异 | 同时核对模型、部署目录和升级路径。包括 19 张表的时间戳可空性、`tenants.config` 与 `limits`。先统计空值并确定来源，禁止用迁移当日冒充历史时间。 |
| 部分表缺少直接的 `tenant_id` 列 | 对 `workflow_approvals` 经实例校验，对 `ontology_source_properties` 经来源与属性两端校验。旧平台共享模型、全局参数、确认令牌另行审查作用域。不能批量补默认租户。 |

**放开不同租户的同名表单编码前**，先确认所有表单行租户明确，清查跨租户引用、空租户、编码规范化碰撞及生成表名冲突。逐个验证编码查询绑定租户并检查外键依赖，确保租户复合唯一键有效。根据目录区分全局唯一约束与独立唯一索引，针对实际对象编写迁移。先在隔离环境验证同租户重复失败、不同租户同码成功、旧表名对应关系不变。若已写入跨租户同码记录，回退到全局唯一前必须先解决冲突，不得自动删改业务编码。

**第二批进度。** [字段规范化](../../../scripts/normalize_business_form_fields.py)、[业务交互修复](../../../scripts/repair_business_interaction_forms.py)、[看板表单修复](../../../scripts/repair_dashboard_forms.py)、[配置修复](../../../scripts/repair_config_text_encoding.py)和[表单物理化](../../../scripts/materialize_business_forms.py)均已显式限定单一租户并默认预览。新物理表保留源记录 ID 并采用租户前缀。历史共表继续按租户读写，自动维护拒绝修改共用表结构。`0060` 只调整表单的全局唯一限制，用户名等其他全局限制另行审查。上述本机差异仍存在，未对本机执行迁移。

## 4. 使用清单

运行 [preflight.sql](preflight.sql) 仅需访问系统目录、迁移版本和表单注册信息。结果中 `fixed`、`form_table`、`version` 为已归类对象，`missing`、`conflict`、`review_mapping`、`review_unassigned` 和非零 `check_routing` 逐项处理。脚本适用于分域前的 PostgreSQL 16 基线。正式迁移还需按目标部署重新比对所有列类型、空值、默认值、约束、依赖、序列、授权和数据量。
