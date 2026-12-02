# 对象与关系结构调整方案

状态：实施中。批次 1 已在本地完成，批次 2–4 尚未开始，进度见第 9 节。规划日期：2026-11-30，对照代码为本地提交 `39a19ff`（0.3.27 草稿）。当前实现见 [知识图谱集成](../architecture/knowledge/graph.md) 和 [数据模型](../architecture/data-model.md)。

本文覆盖 6 项结构调整：配置入表与多来源、多对多关系实例、稳定记录标识、表单关联字段对应到对象关系、Neo4j 改为派生索引、前端推断关系改为后端候选。2026-11-30 已确认的决定见第 8 节。

## 1. 现状与问题

| 方面 | 现状 | 问题 |
| --- | --- | --- |
| 记录来源 | `ontology_objects.metadata_json.record_binding = {form_id, key_field, property_fields}`，一个对象只能绑定一个表单 | 没有外键，表单删除或字段改名不会被数据库拦住；影响分析、属性删除保护都要扫 JSON；无法把多个工厂或多个表单的同类记录归到一个对象类型 |
| 关系匹配 | `ontology_relations.metadata_json.record_link = {source_field, target_field}`，运行时按"来源属性值 = 目标主键值"现查 | 只能表达"一个字段指向一个主键"的多对一；不能手工建立或删除某一条关联；多对多无法表示 |
| 记录标识 | 对象记录以业务主键标识，`instance_id = "{object_id}:{key}"` | 修改主键要在同一事务里改写所有引用该主键的字段（`_rename_record_links`），受权限、表单规则和记录状态影响容易整次回滚；`ontology_record_metadata` 已按 `(form_id, record_id)` 存储，两套标识并存 |
| 表单关联字段 | 表单的「关联」控件存目标记录的数字 ID（`relation_config.target_model`，仅单选） | 与对象关系完全独立；业务人员在表单里选好的关联，在关系探索里看不到，还要另配一遍关系匹配 |
| Neo4j | 种子数据、知识卡片、`model_driven_data` 各自写入；节点没有 `tenant_id`；对象与关系模型不同步到 Neo4j | 图谱与对象关系是两套数据；多租户下会串数据；关系上的「进入图谱」开关已在 0.3.27 隐藏 |
| 推断关系 | 前端 `manufacturingMatch.ts`、`relationshipAttributeDiscovery*.ts`、`relationshipMaterialTrials.ts`、`relationshipValveDurability*.ts`、`relationshipMaterialParameterReview.ts` 在浏览器里推断候选边；写死 `product_spec`、`process_fit`、`demo_relation_valve_*`、`VALVE-03`、`A280G6 RH` 等对象编码和记录 | 推断结果不能审核、不能保存；每个账号每次打开都重新计算；换一个业务场景就要改前端代码 |

## 2. 目标模型

```text
ontology_objects ──< ontology_object_sources ──< ontology_source_properties >── ontology_fields
        │                     │ (form_id → forms)
        │
ontology_relations ──< ontology_relation_rules
        │
        └──< ontology_links (source_form_id, source_record_id) → (target_form_id, target_record_id)
```

### 2.1 记录来源：`ontology_object_sources`、`ontology_source_properties`

- `ontology_object_sources`：`id`、`tenant_id`、`object_id`（外键，级联删除）、`form_id`（外键，级联删除，与表单删除流程保持一致）、`key_field`、`position`（列表顺序，第一个为兼容接口返回的主来源）、审计字段。唯一约束 `(tenant_id, object_id, form_id)`。
- 同一对象的所有来源须把业务主键映射到同一个对象属性，主键字段类型一致。
- 对象作为关系来源端时，每个来源都须映射该关系的匹配属性，且字段类型与目标主键一致，否则保存来源返回 422。
- `ontology_source_properties`：`source_id`（外键，级联删除）、`field_id`（外键到 `ontology_fields`）、`form_field`。唯一约束 `(source_id, field_id)`。
- 多来源采用**并集**语义：每个来源表单各自提供一批对象记录，例如两个工厂各有一张物料表，都归入「物料」对象。同一对象下的业务主键仍要求唯一，保存来源时检查冲突；运行时发现重复主键继续返回 409。
- 不做**合并**语义（多个表单按主键拼出同一条记录的不同属性）。合并需要字段优先级和冲突处理，另立方案。
- 属性删除保护、影响分析改为查询 `ontology_source_properties`，不再扫 JSON。

### 2.2 关系规则：`ontology_relation_rules`

一条关系可以有多条规则，规则只描述"怎样得到关联"，不存关联结果。

| `rule_type` | 含义 | 配置 |
| --- | --- | --- |
| `property_match` | 现有的记录匹配：来源属性值等于目标主键值 | `source_field_id`、`target_field_id` |
| `form_reference` | 表单「关联」字段存的目标记录 ID 直接作为关联 | `source_id`（哪个来源表单）、`form_field`（关联字段），目标表单必须是目标对象的来源之一 |
| `manual` | 只使用手工或候选审核写入的关系实例 | 无 |

### 2.3 关系实例：`ontology_links`

- 字段：`id`、`tenant_id`、`relation_id`、`source_form_id`、`source_record_id`、`target_form_id`、`target_record_id`、`origin`（`manual` / `candidate`）、`origin_ref`（候选 ID 等）、`created_by`、时间戳。
- 唯一约束 `(tenant_id, relation_id, source_form_id, source_record_id, target_form_id, target_record_id)`，天然支持多对多。
- 只保存**显式**关联：手工建立的和候选审核通过的。`property_match` 与 `form_reference` 在读取时按规则现算（已在 0.3.27 下推到数据库筛选），不物化，避免记录修改后关联过期。
- 来源记录删除或归档后，显式关联保留但不显示；记录恢复后重新可见。另提供清理孤立关联的管理接口。

未采用的方案：所有关联都物化到 `ontology_links`，在 `records.py` 保存记录时同步更新。查询更简单，但每条写入路径（界面、导入、映射同步、AI 工具）都要触发维护，并需要重建任务处理漂移。出现性能问题时再评估。

### 2.4 稳定记录标识

- 对象记录统一以 `(form_id, record_id)` 标识，`instance_id` 改为 `"{form_id}:{record_id}"`。业务主键继续用于显示、搜索和按主键打开。
- 接口兼容：`GET /ontology-objects/{id}/record?key=` 保留；新增 `?form_id=&record_id=` 定位方式，批量读取接口同时接受两种引用。前端关系图的节点 ID 改用稳定标识，主键修改后不再需要 `renameRelationshipNode` 重命名节点。
- 修改主键：显式关联和 `form_reference` 关联不受影响；`property_match` 关联仍依赖字段值，保留现有的级联改写，但只处理 `property_match` 规则。

### 2.5 表单关联字段对应到对象关系

- 管理员在关系上新增 `form_reference` 规则：选来源对象的某个来源表单，再选其中一个「关联」字段；系统校验该字段的目标表单是目标对象的来源之一。
- 也可以在「对象与关系」里按已发布表单的关联字段生成关系候选（见 2.7），审核后自动建关系和规则。
- 表单关联字段只支持单选，所以一条规则表示多对一；多对多通过显式关联或多条规则实现。
- 权限沿用现有规则：读取关联时检查两端表单的查看权限和关联字段的字段权限，无权时显示为受限。

### 2.6 Neo4j 改为派生索引

- 新增投影服务，把已发布对象的记录和关联写成 `(:OntologyRecord {tenant_id, object_code, form_id, record_id, key})` 与 `[:LINK {tenant_id, relation_code, origin}]`，按 `(tenant_id, form_id, record_id)` 做 `MERGE`，并建立唯一约束。
- 触发时机：发布对象模型后、显式关联变更后，以及管理员手动「重建图谱」。投影是异步的、可重建的；Neo4j 不可用时关系探索、影响分析等对象功能照常使用关系型数据库，只有依赖图谱的多跳分析返回 `GRAPH_UNAVAILABLE`。
- 现有图谱写入（业务种子、知识卡片、`model_driven_data`、AI 抽取）补上 `tenant_id`，所有图谱读取按租户过滤。旧的无租户节点由重建命令清理，只删除投影使用的标签，不动知识卡片。
- 重新启用关系上的「进入图谱」开关，决定该关系是否投影到 Neo4j。

### 2.7 推断关系改为后端候选

- `ontology_candidates` 新增 `candidate_type = "link"`，`payload` 包含 `relation_code`（或建议新建的关系）、两端 `(form_id, record_id)`、规则依据和置信度。审核通过写入 `ontology_links`（`origin = candidate`），驳回只改状态，与现有对象、属性、映射候选一致。
- 后端候选生成器按配置运行，替代前端推断：
  - 属性匹配：沿用前端的区间重叠、数值相等、点落区间、类别相等、记录引用规则和单位换算，迁到后端。
  - 制造适配：`process_fit` 一类枢纽对象连到唯一产品、材料、工艺时提出候选，对象编码和字段从生成器配置读取，不再写死。
  - 表单关联字段：发现未对应到对象关系的关联字段时提出关系候选。
- 前端只展示后端返回的待审核候选（虚线），点开显示依据，管理员可直接批准或驳回。
- 水阀耐久对比、选材参数审查属于分析视图，不是关系。方案是把对象编码、字段和对照牌号移到分析配置里，前端按配置渲染，去掉 `VALVE-03`、`A280G6 RH` 等写死的记录。

## 3. 接口变化

| 接口 | 变化 |
| --- | --- |
| `PUT /ontology-objects/{id}/record-binding` | 保留，写入单个来源（兼容旧前端）；新增 `GET/POST/PUT/DELETE /ontology-objects/{id}/sources` 管理多个来源 |
| `PUT /ontology-relations/{id}/record-link` | 保留，写入一条 `property_match` 规则；新增 `/ontology-relations/{id}/rules` 管理规则 |
| 新增 `GET/POST/DELETE /ontology-links` | 查询、建立、删除显式关联，写入审计日志；仅管理员可写，查看按两端记录权限过滤 |
| 对象记录读取 | `instance_id` 改为稳定标识；新增 `form_id + record_id` 定位；关联分区增加 `origin`（规则或显式） |
| 新增 `POST /semantic-assets/graph/rebuild` | 管理员重建图谱投影 |
| 候选 | `generate` 接受生成器类型；候选列表支持 `candidate_type=link` |

## 4. 迁移与回滚

- `0052_ontology_sources_rules`（批次 1）：建 `ontology_object_sources`、`ontology_source_properties`、`ontology_relation_rules`，把每个对象的 `record_binding` 拆进来源表，把 `record_link` 转成 `property_match` 规则。目标表已有数据时跳过复制，可重复执行。
- `ontology_links` 随批次 2 的迁移建立。
- 迁移后一个版本内保留 `metadata_json` 中的旧配置，但代码只读新表；`downgrade` 把每个对象排在第一位的来源和每条关系的第一条 `property_match` 规则写回 JSON 再删表，可回到 0.3.27。多来源对象回退后只保留主来源。
- 引用不存在表单的对象和引用不存在属性的映射不迁移，迁移日志逐条写出警告。
- SQLite 演示库不走 Alembic，由启动时的 `init_db` 执行同样的复制（`app/services/ontology_source_backfill.py`）。每个对象和关系处理后在 `metadata_json` 记下标记，管理员之后移除的来源或规则不会在重启时被旧 JSON 恢复。
- Neo4j 不需要数据迁移，部署后执行一次重建。
- 生产迁移前按惯例备份 PostgreSQL，在备份副本上演练升级和回退。

## 5. 分批实施与验收

| 批次 | 内容 | 依赖 | 验收 |
| --- | --- | --- | --- |
| 1 | 2.1 记录来源入表与多来源、2.2 规则表（先只有 `property_match`）、迁移 0052 | 无 | 旧配置迁移前后对象记录、关联、影响分析结果一致；两个来源表单的记录同时出现在一个对象下；重复主键 409；downgrade 往返 |
| 2 | 2.4 稳定标识、2.3 显式关联与多对多 | 批次 1 | 修改主键后显式关联保持；多对多建立、删除、审计；无权记录显示受限；前端节点 ID 切换后图谱测试通过 |
| 3 | 2.5 表单关联字段规则、2.6 Neo4j 投影与租户隔离 | 批次 2 | 表单里选好的关联直接出现在关系探索；两个租户的图谱互不可见；Neo4j 不可用时对象功能正常；重建可重复执行 |
| 4 | 2.7 后端候选生成器与审核、分析视图配置化、删除前端写死逻辑 | 批次 2 | 前端不再出现写死的对象编码和记录；候选批准后成为显式关联；现有水阀演示在新配置下结果不变 |

每批独立通过后端完整回归、前端测试与构建，PostgreSQL 专项测试覆盖新迁移和新查询；涉及界面的批次做浏览器验收。

## 6. 不在本方案内

- 多来源的合并语义（多个表单拼成同一条记录）。
- 关联的物化与增量维护。
- 按对象、动作配置的权限（Foundry 底座中的对象动作）。
- 关系探索之外的图谱可视化重做。

## 7. 风险

- 迁移碰到脏配置：旧 JSON 可能引用已删除的表单或字段，迁移需列出而不是失败或丢弃。
- 前端节点 ID 切换影响关系图、对象详情和记录编辑等多个页面，批次 2 需要完整回归。
- 后端候选生成需要读取大量记录，生成任务需要分页、限量，并在后台运行。
- 本机没有 PostgreSQL 与 Neo4j，迁移和投影需要在 CI 或隔离环境中验证。

## 8. 已确认的决定（2026-11-30）

- 版本归属：[0.4.0 阶段规划](roadmap-0.4.0.md) 维持原范围。本方案按批次以 0.3.x 日常版本发布，每批一个版本，不并入 0.4.0。
- 多来源采用并集语义（2.1）。
- 按规则得到的关联读取时现算，不物化；关系实例表只保存手工与候选审核通过的关联（2.3）。
- 手工建立或删除关联仅限管理员（第 3 节）。
- 水阀耐久对比、选材参数审查等分析视图改为读取后端配置，去掉写死的对象编码和记录（2.7）。

按版本规则，0.3.27 草稿发布后才能开下一版本。0.3.27 当前因 GitHub 推送权限未部署，批次 1 先在本地开发，0.3.27 发布后再以 0.3.28 建立草稿。

## 9. 实施进度

批次 1（本地完成，未提交、未发布）：

- 模型与迁移：新增三张表和迁移 `0052_ontology_sources_rules`，迁移测试覆盖复制、重复执行和回退。
- 后端：对象记录列表、详情、附件、编辑、关联读取和影响分析遍历全部来源。管理员接口新增 `POST/PUT/DELETE /semantic-assets/ontology-objects/{id}/record-sources[/{source_id}]`。原 `PUT record-binding` 仅在对象最多一个来源时可用，多来源时返回 409。被已保存同步配置使用的来源不能删除或改换表单。
- 前端：对象实例配置的「记录来源」页按来源切换、添加和移除；关系匹配只列出所有来源都映射了的属性；同步绑定可以选择对象的任一来源表单；对象记录显示所属来源表单。
- 浏览器验收（本地 SQLite 库的副本）：启动后 11 个对象来源和 7 条关系规则从旧配置复制成功；添加第二个来源后列表、详情和批量读取包含两个来源的记录并显示所属表单；缺少关系匹配属性的来源保存被拒绝并提示原因；移除来源后恢复单来源；关系匹配页读取新规则表。
- 尚未验证：PostgreSQL 上的迁移与查询。
