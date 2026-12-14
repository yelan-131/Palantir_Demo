# PostgreSQL 分域迁移与回退

2026-12-13 · [设计总览](README.md) · [110 张固定表归属](catalog.md) · [隔离验证](verification.md)

**日常更新保留原布局。** PostgreSQL 默认使用 `public`，常规升级目标为 `0060_form_tenant_keys`。需要切换时，在停写窗口显式执行 [0061_domain_schemas](../../../backend/alembic/versions/0061_domain_schemas.py)。切换范围是整个数据库，所有租户和服务须同时切换。SQLite 始终沿用原表名。

## 1. 数据如何定位

| 数据 | 切换后的示例 | 访问规则 |
| --- | --- | --- |
| 租户和账号 | `iam.tenants`、`iam.users` | 表单、单据、流程继续使用原有外键 |
| 配置和已发布版本 | `studio.forms`、`studio.form_versions`、`system.system_settings` | 继续按租户、版本和权限读取，配置格式不变 |
| 单据 | `business.dynamic_records`、`business.t3_business_material` | 包括历史共表和分析表单物理表，`forms.table_name` 只存原始表名 |
| 审批、审计 | `workflow.workflow_instances`、`audit.audit_logs` | 单据提交、流程启动、审计仍共用本地事务 |
| 迁移版本、未登记对象 | `public.alembic_version`、历史备份 | 版本表只授予查询权，备份不搬迁、不分配业务权限 |

[固定表清单](../../../backend/app/core/database_domains.py)驱动 ORM、外键和原生 SQL 的表名解析。分域应用的搜索路径排除 `public`。旧迁移按原有布局执行，[Alembic](../../../backend/alembic/env.py) 对比元数据时限定在 ORM 管理的表内。迁移通过 `ALTER TABLE … SET SCHEMA` 原位移动，保留数据、对象编号、外键、索引和列所属序列。不会按表名前缀猜测未登记表的用途。

## 2. 三种数据库账号

| 连接 | 配置与职责 |
| --- | --- |
| 迁移管理员 | 拥有现有表，有建 Schema、转移所有权和设置角色默认权限的能力。只用于维护窗口 |
| 日常服务 | 使用独立登录，如 `mf_runtime`。设 `DATABASE_SCHEMA_MODE=domains` 和 `FORM_DDL_ENABLED=false`。允许查询和增删改业务行、使用序列，不能建表、改表、清空整表或迁移结构 |
| 设计服务 | 使用另一独立登录，如 `mf_designer`。设 `DATABASE_SCHEMA_MODE=domains` 和 `FORM_DDL_ENABLED=true`。额外允许在 `business` 建表、维护登记的物理表，并引用租户与人员主键。新表与序列自动授权给运行账号 |

设计连接只用于受控发布和维护。两个角色均有应用表读写权，租户、行级和字段授权仍由业务层执行。新增物理表或改变字段结构必须经设计端。日常端遇到缺少结构的请求返回 409。分域后普通表单编辑禁止直接替换存储绑定。删除专用物理表草稿时，设计端会锁表并在同一事务内移除空表和登记。共享表、含任意记录的表（含软删除记录）均拒绝删除。

`FORM_DDL_ENABLED=auto` 是默认值。在 `public` 中沿用自动建表，在 `domains` 中关闭自动建表。生产启动时会核对数据库的有效 CREATE 权限。不要用数据库管理员启动分域后端。

## 3. 切换步骤

以下命令在仓库根目录执行。为各进程独立注入连接信息。Alembic 与后端使用 `POSTGRES_HOST/PORT/DB/USER/PASSWORD`，psql 使用 `PGHOST/PGPORT/PGDATABASE/PGUSER` 和密码文件。每次切换登录都要核实两个客户端指向同一目标库。首次空库安装还要传入一次性 `PALANTIR_SEED_ADMIN_PASSWORD`。先在目标库的隔离恢复副本完成全流程。

1. **停写并备份。** 暂停接口、任务、同步和设计服务，排空连接。按[备份说明](../../operations/private-deployment.md)保存数据库、角色、文件和部署配置，验证可恢复。记录分租户行数、序列、外键、所有者和授权。查清依赖 `public` 的外部 SQL、视图、函数、独立序列和未登记物理表。
2. **核对基线。** 以迁移账号完成[旧库核查与升级](tenant-upgrade.md)，执行[只读预检](preflight.sql)。核实基线为 `0060`，解决缺表、错误租户、系统列不全、重名及异常绑定。目标 11 个 Schema 必须尚未被占用。

```bash
(cd backend && DATABASE_SCHEMA_MODE=public python -m scripts.upgrade_database)
psql -X -v ON_ERROR_STOP=1 -f docs/design/database/preflight.sql
```

3. **原位迁移。** 确认已由管理员准备两个无角色继承、无额外管理权限、不能在 public 建表的专用 LOGIN 账号。脚本不创建登录或保存密码。迁移的默认锁等待上限为 5 秒。锁等待或清单校验失败会回滚该事务。

```bash
(cd backend && DATABASE_SCHEMA_MODE=domains python -m alembic upgrade 0061_domain_schemas)
psql -X -v ON_ERROR_STOP=1 -v runtime_role=mf_runtime -v designer_role=mf_designer \
  -f docs/design/database/domain-permissions.sql
```

4. **核对表单结构。** 将后端连接切换为设计账号。先运行[只读检查](../../../backend/scripts/prepare_domain_forms.py)。发现缺列或缺索引时，先核对输出，确认后才运行下方第二条命令。补齐操作在单个事务中复查并提交，不创建遗失的表。历史共享表、索引定义冲突和租户归属问题需要单独处理。结构补齐不会恢复遗失的历史数据。

```bash
(cd backend && DATABASE_SCHEMA_MODE=domains python -m scripts.prepare_domain_forms)
(cd backend && DATABASE_SCHEMA_MODE=domains FORM_DDL_ENABLED=true python -m scripts.prepare_domain_forms --apply)
```

5. **验证后开放。** 所有进程切换到对应账号和分域配置，重建连接池。私有化 Compose 的 `POSTGRES_USER` 和 `POSTGRES_PASSWORD` 用于迁移，`APP_DB_USER` 和 `APP_DB_PASSWORD` 用于后端，须同时配置。独立部署直接给相应进程注入自己的 `POSTGRES_*`。检查 `/api/v1/system/readiness` 返回的版本和数据库状态，核对原行数和关键单据，验证不同租户、发布、取号、审批、审计和看板。外部导入先执行 `--dry-run`，正式导入会覆盖目标数据。

迁移、授权与结构准备是独立事务。后两步失败时保持停写，复核原因后可以重跑授权和准备，或按下一节回退。常规部署命令不会自动切换布局。私有化使用一次性 `migrate` 服务，可用 `docker compose --env-file .env -f docker/docker-compose.release.yml run --rm --no-deps -e DATABASE_SCHEMA_MODE=domains migrate alembic upgrade 0061_domain_schemas` 替换第 3 步的 Python 命令。

[配置投影 0062](config-documents.md)在完成本页切换后独立启用。普通部署可识别 `0061` 和 `0062`，不会在两者间自动迁移。

## 4. 回退到 0060

已登记[独立明细](detail-storage.md)的环境先单独处理子表。暂停后会保留子表和历史，0061 的固定迁移清单不包含这些对象。此时应保持分域布局，未经归档及副本演练请勿撤销分域授权或降级。

若已启用 `0062`，先将三个配置读取开关恢复为 `legacy`，停写并按[配置回退步骤](config-documents.md#3-对照和回退)撤销配置投影，确认版本回到 `0061`。

先再次停写并备份，保存切换以来的新记录和登记信息。以原迁移管理员运行。若未成功执行授权，跳过第一条命令。两份 SQL 文件须保留在同一目录。

```bash
psql -X -v ON_ERROR_STOP=1 -v runtime_role=mf_runtime -v designer_role=mf_designer \
  -f docs/design/database/domain-permissions-revert.sql
(cd backend && DATABASE_SCHEMA_MODE=domains python -m alembic downgrade 0060_form_tenant_keys)
```

回退脚本撤销专用授权及默认权限，交还物理表归属。降级按当前登记表反向移动，包含上线后新增的表。遇到同名对象、未登记表或额外依赖时中止，禁止用 `CASCADE` 强删。若授权已撤销而降级失败，修复后再降级，或在仍为 `0061` 时重跑授权。回退成功后恢复原账号与 `DATABASE_SCHEMA_MODE=public`，按原策略设置建表开关，重启并核对数据。该操作保留新增字段与记录，不会撤回切换后的业务写入。
