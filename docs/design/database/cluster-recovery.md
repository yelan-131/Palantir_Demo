# PostgreSQL 16 异地物理备份与时间点恢复

[数据库设计](README.md) · [集群部署与整站接管](cluster.md) · [逻辑备份与异地取回](continuity.md) · [物理归档工具](../../../docker/cluster/archive.py)

主站不可用或误操作已复制到所有节点时，在独立恢复环境读取 pgBackRest 仓库。本流程覆盖整个 PostgreSQL 实例，包括所有数据库、租户、角色和 WAL。应用附件、Neo4j、证书、部署清单以及 etcd 状态需分别备份。原有逻辑备份可继续用于单库提取。

## 1. 上线前检查

- 在不同故障域开通独立的 S3 仓库。限制到本集群专属桶和路径，开启版本控制并设置独立账号管理的防删除副本。写入身份需要列举、读取、上传、分段上传和受控清理权限。保留策略会删除过期对象，先验证对象锁和生命周期规则与清理策略兼容。禁止让不同集群共用同一前缀。
- 在密钥系统保留仓库加密口令、集群系统标识和应急只读访问凭据。备份与恢复共用加密口令，轮换 S3 访问身份时不要同时替换这个口令。口令与备份全部遗失将导致无法恢复。恢复账号只允许列举和读取所需对象。
- 生产节点使用同一个专属仓库。将节点的 `archive.json` 放入受保护的部署目录，禁止写进 Git、镜像、命令行或日志。容器初始化将配置复制到 `/etc/cluster/archive.json`，以 postgres 用户运行 `configure`，在 `/run/cluster/pgbackrest.conf` 生成私有配置。拒绝向容器额外注入 `PGBACKREST_*` 环境覆盖。
- 确认节点时钟、DNS、S3 证书链、跨站吞吐、出站访问和本地 WAL 空间。保留生产对象仓库的独立监控，跟踪最后成功备份时间、归档失败、最老未归档段和主机可用磁盘。长时间归档失败会使 WAL 积压，禁止手动删除 `pg_wal` 文件。

| archive.json 字段 | 取值 |
| --- | --- |
| `type` | 生产固定 `s3`，独立离线演练才允许 `posix` 和 `--lab` |
| `cipher_pass` | 单独生成的 48 至 128 位随机十六进制口令，建议 64 位，仓库使用 AES-256-CBC 加密 |
| `bucket`、`path` | 3 到 63 位小写字母、数字、连字符的桶名，以及形如 `/site-a/cluster-a` 的唯一前缀 |
| `endpoint`、`region` | 标准 HTTPS 端口的服务域名，不带协议、端口和路径。使用路径式桶访问并验证服务端证书。区域按仓库实际配置填写 |
| `key`、`secret` | 仅该仓库使用的访问标识和访问密钥 |
| `retention_full`、`retention_diff` | 可选整数，默认保留 4 份全备和 14 份全备与差备合计，范围分别为 2–365 和 1–365 |

WAL 保留跟随全备。全备过期后依赖它的差备也会到期。容量规划需包含下一次全备、增长的 WAL 和对象版本，不能把保留份数直接当作天数。详见 [pgBackRest 保留策略](https://pgbackrest.org/configuration.html#section-repository)。

## 2. 建仓、自动备份与巡检

各节点使用 `archive_mode=on`，按完成的 WAL 段持续归档。集群参数设置 `archive_timeout=60s`，实际可恢复时间还受上传、重试及网络影响。备份进程在本地 Unix 套接字核对 PostgreSQL 角色和系统标识，并通过双向 TLS 访问本机 Patroni 的 `/primary`。备库定时任务直接返回，手工写操作要求当前节点持有主库身份。

在新环境确认主库后执行一次初始化并完成首次全备。以下 `DB_MEMBER` 为已核验的主库容器名，所有示例均在部署主机上执行。

```bash
: "${DB_MEMBER:?select the current primary container}"
docker exec -u postgres "$DB_MEMBER" python /opt/cluster/archive.py init
docker exec -u postgres "$DB_MEMBER" python /opt/cluster/archive.py full
docker exec -u postgres "$DB_MEMBER" python /opt/cluster/archive.py status
```

将 status 返回的 `system_id` 与源库 `SELECT system_identifier FROM pg_control_system()` 比对，并把确认值作为字符串独立登记。备份列表中的 `stop` 是 UTC 时间戳，单位为秒。

| 任务 | 操作 |
| --- | --- |
| 首次建仓 | `init` 执行 stanza-create 和 check。已有仓库身份不一致时停止并排查，禁止删除仓库强行重建 |
| 自动备份 | 每个可选主节点每 5 分钟触发一次 `scheduled`，仅在主库运行。按仓库最新成功记录判定，无全备或最近一次全备已满 7 天时做全备，否则距上次备份满 24 小时做差备。可手动执行 `full` 或 `diff`，手工差备需要已存在的全备 |
| 日常检查 | 在主库定期执行 `check` 检查归档链路，单独在维护窗口执行 `verify` 检查仓库。非零退出、备份超过约定时限、角色切换期间未收到确认或进度长时间停滞都需告警。切换后先查 status，再确认新主的 check 和下一轮 scheduled |
| 恢复演练 | 定期从异地只读凭据取回副本，在隔离环境执行下面的完整恢复和指定时间恢复。保留校验记录、实际可恢复时间与从启动到业务验收的时长 |

部署若未安装定时器，在每台可选主机的调度系统中运行以下命令，避免同一节点重复设置。手动调用和定时任务共享本机锁，重叠任务会退出。

```bash
: "${DB_MEMBER:?select the database container on this host}"
docker exec -u postgres "$DB_MEMBER" python /opt/cluster/archive.py scheduled
```

## 3. 在异地空卷恢复

1. 选用与源库一致的 PostgreSQL 16 和扩展版本。新建恢复容器，使用集群镜像的 `recovery` 入口、独立空卷 `/recovery`、新建的私有 `/bundle`。生产恢复包只包含 `role`（内容 `production-dr`）与只读身份的 `archive.json`。不要挂载源 PGDATA、旧控制卷、etcd 或应用凭据。只允许向异地仓库和必要的 DNS 出站，不暴露端口，不允许接入原集群网络。使用 POSIX 离线演练时需要独立测试仓库 `/repository` 和演练模式。
2. 在恢复环境检查 `status` 与 `verify`。从独立记录核对原系统标识、备份标签、可用 WAL 和误操作发生时刻。若任一项不确定，保持隔离。
3. 在全新空卷上二选一。无目标时恢复到可用的连续 WAL 末尾。需要时间点恢复时设置 `RECOVERY_UTC`，例如 `2026-12-13T04:30:00Z`，应选在误操作提交之前。时刻必须晚于至少一份已保留备份的完成时间且不能在未来。程序明确选择目标之前最近完成的备份，禁止缺少匹配备份时静默回退。

```bash
set -eu
: "${RECOVERY_MEMBER:?select a new isolated recovery container}"
: "${ORIGINAL_SYSTEM_ID:?supply the independently recorded database identifier}"
docker exec -u postgres "$RECOVERY_MEMBER" python /opt/cluster/archive.py status
docker exec -u postgres "$RECOVERY_MEMBER" python /opt/cluster/archive.py verify
args=(restore --confirm "$ORIGINAL_SYSTEM_ID")
if test -n "${RECOVERY_UTC:-}"; then args+=(--target "$RECOVERY_UTC"); fi
docker exec -u postgres "$RECOVERY_MEMBER" python /opt/cluster/archive.py "${args[@]}"
docker exec -u postgres "$RECOVERY_MEMBER" pg_ctl -D /recovery/pgdata -l /recovery/replay.log -w -t 300 start
docker exec -u postgres "$RECOVERY_MEMBER" psql -X -h /recovery/socket -U postgres -d postgres -c \
  "SELECT pg_is_in_recovery(), pg_last_wal_replay_lsn(), pg_last_xact_replay_timestamp(), current_setting('transaction_read_only');"
```

4. `restore` 只还原文件并重建隔离配置，失败留下占用卷。另取空卷重试，禁止覆盖。只允许本机 postgres 用户走独立 Unix 套接字，默认事务只读，停用归档、主库回连和逻辑订阅工作进程。已有表空间映射到 `/recovery/tablespaces`。新增表空间后应及时重做全备，避免跨越表空间变更的回放写入原有绝对路径。
5. `pg_ctl` 报告可连接并不能证明已达到目标。最新恢复需确认恢复已结束，PITR 需确认 `pg_is_in_recovery()` 为真且 `SELECT pg_get_wal_replay_pause_state()` 返回 `paused`。核对回放日志、目标时间与时间线、最近事务、各租户关键行数、序列和扩展。若启动超时，先检查进程和日志，禁止直接以相同目录再做 restore。WAL 缺段或目标未达时不要放行业务。参考 [PostgreSQL 连续归档与恢复](https://www.postgresql.org/docs/16/continuous-archiving.html) 和 [pgBackRest 恢复选项](https://pgbackrest.org/command.html#command-restore)。
6. 此副本仅用于隔离检查与取数。整站恢复上线前，应在独立控制面确认旧站断写及网络隔离、核对数据损失范围并获得业务批准。由恢复负责人另行建立新的受控集群、独立归档前缀及凭据，完成只读验收、备份验证和受控写入口切换。工具不会在主站失联时把恢复副本自动开放给业务。
