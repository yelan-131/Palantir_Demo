# 数据库诊断和主备切换

2026-12-13 · [健康检查](health.md) · [趋势与异地备份](continuity.md) · [验证记录](verification.md)

平台管理员进入「设置中心 → 平台管理 → 数据库运维」。在「性能诊断」展开耗时占比高的指纹，查看索引建议和主从状态。在「趋势与告警」检查容量预测、消息渠道和恢复记录。数据库统计跨租户，普通租户管理员只看本租户审计与归档。本次升级无需迁移业务表。

## 现场排诊

`GET /api/v1/admin/database-operations/diagnostics` 仅允许平台管理员访问，禁止缓存。页面按打开或刷新时的快照展示。SQLite 返回未接入。PostgreSQL 16 各探针在只读事务内使用独立保存点，限制单句 1.5 秒、等锁 150 毫秒。不可测项留空，切勿按零处理。

| 入口 | 数据口径 | 建议操作 |
| --- | --- | --- |
| SQL 耗时 | 当前库顶层指纹的累计执行时间前 10，分母为全部可见顶层指纹。平均耗时按调用数加权。缓冲命中率只计共享块，临时读写按块大小换算 | 对照「数据库健康 → 慢查询」的指纹。临时读写高时检查排序或哈希，高频短查询检查循环请求，峰值突出时对照锁等待 |
| 索引建议 | 每类最多 5 项。表 ≥ 8 MiB、顺扫 ≥ 20 次且不少于索引扫描、平均每次读取 ≥ 1 万行。未扫描普通索引 ≥ 1 MiB。重复候选按键序、包含列、排序、操作符类及存储选项等比对 | 先检查统计重置时间、月末任务、备库读量、写入成本和依赖。在隔离环境复核计划。不会执行用户 SQL，也不会自动建删索引 |
| 主从复制 | 主库显示物理发送连接，差距是当前 WAL 位置到对端回放位置的字节数，详情最多 16 项。备库仅报告接收状态、暂停和已收到尚未回放的字节 | 查看时间、趋势和回放进度。连接数可能包含没有回放位置的客户端，不足以证明可提升。应用库断开时登录鉴权也可能不可用，请从部署主机检查集群 |

指纹统计需要提前预加载并在当前库启用 `pg_stat_statements`，以及 `pg_read_all_stats` 的可见性。系统只读取统计数字及指纹，不采集 SQL 正文、参数、复制地址或账号。业务库缺扩展不会自动安装。复核权限范围后再授权。索引候选排除主键、唯一、约束、聚簇、复制标识、分区、表达式和部分索引等，不覆盖所有类型。

## 容量与通知

沿用[持续采样目录](continuity.md)和[磁盘采集器](health.md)。`GET /api/v1/admin/database-operations/monitor?hours=24` 新增 `forecast`、`delivery`。切换图表时段不会改变预测的历史范围。

- 分开估计数据库占用及整个卷的可用空间。取最近最多 8 天的小时中位数，计算间隔至少 6 小时的点对变化率中位数，展示日变化、历史斜率四分位区间和 7 天、30 天推算。30 天为线性外推，未模拟新业务、周期清理或扩容。
- 至少覆盖 24 小时、有 24 个各含 30 份以上有效样本的小时、分钟覆盖率至少 60%、近 10 分钟至少 3 份样本。最新值超过 5 分钟即过时。近期数据库使用最多 10 个读数校正，卷使用最近 3 个。空间恢复时如与基线冲突，暂缓判断。容量变化后重新积累卷样本，同容量换卷无法自动识别。
- 稳定下降且预计 7 天内降至 10% 或已达阈值时，连续两次确认触发预警。低于 10% 仍按原规则触发严重告警。趋势方向混杂时不推算耗尽日，观测中断不会解除告警。
- 配置备库目标后，每分钟对**全部**物理连接检查实际流复制及回放差距。写入口在恢复或默认只读、达标数量不足连续两次则严重告警。权限不足或回放差距未知导致不能判断是否达标时单独预警。两次正常采样解除。关闭规则或缺样时，既有事件可能保持未解除。

在[数据库运维覆盖文件](../../../docker/docker-compose.database.yml)的后端服务环境配置以下变量，变更后重建后端。凭据由运行环境注入，不提交到仓库。仅提供机器人凭据值，不填 URL。两个机器人可分别启用，首次使用应接入专用测试群。

| 变量 | 默认与含义 |
| --- | --- |
| `DATABASE_EXPECTED_STANDBYS` | 0 关闭复制告警。只在监测写入口时设置，范围 1 到 16 |
| `DATABASE_REPLAY_LIMIT_MIB` | 回放差距上限默认 64 MiB |
| `DATABASE_WECOM_KEY` | 企业微信群机器人 key，默认关闭 |
| `DATABASE_DINGTALK_TOKEN`、`DATABASE_DINGTALK_SECRET` | 钉钉群机器人令牌和加签密钥，需同时提供。确保服务器时钟同步 |

只在事件触发和解除时入队，随事件同事务提交。消息含规则、UTC 时间、处置建议，关键词为「数据库告警」。仅请求固定 HTTPS 地址，检查机器人返回码，不跟随重定向。每渠道每分钟最多一批，失败后间隔 1、2、4 分钟重试，共最多 4 次，24 小时过期。记录保留 8 天。更换群目标后不会把积压消息发往新群。已接收但回执丢失时可能重复。状态「已配置」仅表示格式通过，在群内核对实际送达时间。应用进程、监测卷或宿主机整体离线时仍需独立外部监控。

跨服务器自动选主与多入口接入参见[集群部署](cluster.md)。集群模式还检查同步备库、指定异地回放、WAL 归档和观测权限。

## 私有双节点演练

[Compose 文件](../../../docker/docker-compose.ha.yml)和[控制工具](../../../scripts/database_ha.py)用于 **全新独立项目**。两个节点在同一 Docker 宿主机使用独立卷，异步物理流复制，写入口 `ha-writer:5432` 仅服务私有网络。单机、入口及控制卷仍有单点风险。无跨机仲裁、自动选举、传输层加密或自动迁移。跨机生产接入应另行落实网络加密、独立故障域、可靠隔离、外部观测和恢复时限演练。主备同步会复制误操作，仍应保留[独立加密备份](continuity.md)。

在仓库根目录使用 Python 3.11、Docker Compose 与 PostgreSQL 16 Alpine、含 stream 模块的 Nginx Alpine。选择独占的 `mfha-` 项目名。注入两个不同的 48 至 128 位随机十六进制凭据，并由密钥系统保管。管理员密码仅初始化使用，复制密码在每次建立备库时需要。克隆的 passfile 由数据库用户私有持有，限制 Docker 和数据卷访问权限。以下示例只在新环境执行一次。

```bash
project=mfha-lab
: "${HA_ADMIN_PASSWORD:?set an independent random credential}"
: "${HA_REPLICATION_PASSWORD:?set a second independent credential}"
export HA_ADMIN_PASSWORD HA_REPLICATION_PASSWORD
python3.11 scripts/database_ha.py init --project "$project"
python3.11 scripts/database_ha.py status --project "$project"
```

核对输出的 `system`、当前主库及代次。写入口对接新环境时，将应用与迁移容器接入外部网络 `${project}_clients`，设置 `DATABASE_BACKEND=postgresql`、`POSTGRES_HOST=ha-writer`、`POSTGRES_PORT=5432`、`POSTGRES_DB=manufoundry`。空库需另行执行项目迁移并创建受限应用账号。管理员角色为 postgres，仅用于维护。备份客户端同样指向 ha-writer，磁盘监测应绑定实际节点卷。现有发布配置仍指向原 postgres 服务，不能把本独立栈当成覆盖文件直接叠加。切换工具不改现网连接，也不接受任意外部集群。

```bash
# 手动核对并填入上一步的 system 数字
: "${HA_SYSTEM_ID:?confirm cluster identity from status}"
python3.11 scripts/database_ha.py seed --project "$project" --source a --confirm "$HA_SYSTEM_ID"
python3.11 scripts/database_ha.py status --project "$project"
```

确认 `pg-a primary` 和 `pg-b standby|streaming`，通过入口写入演练记录并核对备库。备库使用 [pg_basebackup](https://www.postgresql.org/docs/16/app-pgbasebackup.html) 后执行 pg_verifybackup。切换前备份、停止业务写入和后台写任务，检查事务与备库延迟。以下示例从 a 切到 b，切回时对调节点。

```bash
python3.11 scripts/database_ha.py switch --project "$project" --source a --confirm "$HA_SYSTEM_ID"
python3.11 scripts/database_ha.py status --project "$project"
# 核实新主、入口重连、关键数据和读写后再建立新备库
python3.11 scripts/database_ha.py seed --project "$project" --source b --confirm "$HA_SYSTEM_ID"
python3.11 scripts/database_ha.py status --project "$project"
```

### 停机、故障与重试

1. 计划切换核对系统标识、数据代次、上下游角色和复制状态。先封锁旧主启动及写入口，停止旧主并确认退出，要求备库回放位置越过旧主干净关库检查点的记录起点。通过后才准许提升，复查角色并重建入口。参阅 [PostgreSQL 故障切换说明](https://www.postgresql.org/docs/16/warm-standby-failover.html)。
2. 旧主已停且无法确认最后提交全部回放时，先保留数据卷、核对业务允许的丢失范围。经负责人明确接受后，才可在上述 switch 命令追加 `--accept-data-loss`。仍要求 Docker 证明旧主已退出并核对旧卷身份。网络超时、宿主失联、容器被删除均不可替代停机证明。异步复制可能丢失已提交事务。
3. 先运行 status。若显示 `blocked-a` 或 `promoting-a`，保持 a 隔离。确认原操作已停止后，如 b 未运行，用 `docker compose -p "$project" -f docker/docker-compose.ha.yml start pg-b` 启动已核对的目标，按原来源重试 switch。若状态已变为 b 但入口失败，执行 `python3.11 scripts/database_ha.py route --project "$project" --source b --confirm "$HA_SYSTEM_ID"`。入口重建会断开既有连接。核对未收到提交回执的写入，勿盲目重放。
4. 同一项目只执行一个控制命令。控制连接关闭会释放内核锁。命令中断后先核对容器、控制卷中的 `/ha/history` 和节点日志。若已安装同代克隆但未启动，重试 seed。若起始 WAL 已被回收，核对当前主库后只停备库，在 seed 追加 `--fresh`，重新校验克隆并保留原备库目录。旧代数据、临时克隆和被替换的目录均不会自动清理，预留额外容量并独立安排留存。
5. 全部角色、回放位置和写入口验证成功后再恢复业务。不要手动修改控制卷、对旧数据目录直接执行提升、启动旧代库，或在未备份时删除卷。控制卷遗失、旧主身份不明、两侧数据分叉时停止自动操作，转入独立备份恢复和差异核对。
