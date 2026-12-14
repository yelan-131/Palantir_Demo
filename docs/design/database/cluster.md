# 跨服务器 PostgreSQL 集群与整站恢复

[设计总览](README.md) · [应用接入](cluster-clients.md) · [物理归档和恢复](cluster-recovery.md) · [隔离验证](verification.md)

适用于新建 PostgreSQL 16 集群。可用主站多数派自动选主，整个站点失联时由恢复负责人核实旧站断写，再开放新站。现有单机、[双节点演练](observability.md)和应用发布不会自动迁移。不要将旧的 `database_ha.py`、双节点卷或手工 promote 操作用在这个集群。

## 1. 先确定故障边界

| 部署位置 | 进程与数据 | 失效时的行为 |
| --- | --- | --- |
| 主站三个独立故障域，每域一台 Linux 服务器 | 每台一个 PostgreSQL / Patroni、etcd 投票成员和 HAProxy。每台独占本机数据库盘和控制盘 | 三票中两票维持共识。当前主库故障时，满足时间线和同步条件的本地备库可竞选。恢复的旧主先重加入备库 |
| 异地一台 Linux 服务器 | 异步流复制，连接同一控制面，禁用竞选、同步提交和应用流量 | WAN 断开时不争抢主库。监控回放差距及复制槽积压 |
| 独立故障域的对象存储 | pgBackRest 加密物理备份、差备、连续 WAL，独立保护的版本副本 | 主站不可用、逻辑误删已复制时，从异地仓库恢复至隔离空卷 |
| 应用服务器 | 依次使用三台主站的 6432 入口，通过 TLS 校验 | 每个入口仅在一个后端通过双向 TLS 的 `/primary` 探测后接流量。旧连接可能中断，需按业务唯一键核对未知提交结果 |

默认一台本地同步备库，严格同步提交。无合格同步备库时普通提交可能等待。失去多数派时停止写服务，不缩减票数、不跳过同步约束。租约 30 秒、检查周期 3 秒、重试 5 秒、时间线检查和选主落后限制 16 MiB 均为启动策略，**不构成恢复时间或零丢失承诺**。变更须核对运行中的 DCS 配置，修改 bootstrap 文件不会更新已有集群。应用不得绕过代理、关闭同步提交或自行切换角色。

## 2. 预检和私有材料

- 核实物理故障域、电源和网络独立性，准备稳定私网 IPv4、时间同步、专用主机、独立加密磁盘和容量告警。主站复制和 etcd 需要低延迟链路。异地使用受控专线或隧道。不要将控制面暴露到公网。
- 生产四台主机均提供专用 `/dev/watchdog`，仅允许预期的容器 postgres 身份读写。确认未被其他服务占用。在独立测试机实测进程冻结、超时复位和恢复后的角色。无法证明旧主会在失去租约前被隔离时禁止上线。演练脚本关闭硬件 watchdog。
- 只放行以下 TCP 流量。主站三个投票成员互通 2380，四个数据库节点访问三个投票成员的 2379，集群内部按需互通 8008 和 5432。应用、迁移和逻辑备份的实际出口仅访问三入口的 6432。节点和恢复环境到各自授权的 S3 端点使用 443。另安排 DNS、时间同步与受控管理通道。
- 基于[清单示例](../../../docker/cluster/inventory.example.json)填写唯一集群名、三台同站异域主机和一台不同站主机。`clients` 仅列实际出口 CIDR，注意 NAT。私有 `archive.json` 由密钥系统提供，要求操作用户持有且权限 0600，格式见[仓库说明](cluster-recovery.md)。一个新集群使用一个空前缀。预留可用的异地只读恢复身份和独立加密口令托管。
- 在受控构建机从仓库根目录构建并测试镜像。将通过验证的镜像按摘要分发并留存，禁止生产主机各自重新构建。另在离线签发机用 Python 3.11 和 OpenSSL 生成仅此一次的初始材料。以下路径由部署人员指定，必须在仓库外。

```bash
docker build -t mf-pg-cluster:acceptance docker/cluster
```

```bash
set -eu
umask 077
: "${INVENTORY_FILE:?supply the verified inventory}"
: "${ARCHIVE_FILE:?select a private S3 configuration}"
: "${NEW_BUNDLES:?select an unused private path outside the repository}"
python3.11 scripts/database_cluster.py --inventory "$INVENTORY_FILE" \
  --archive "$ARCHIVE_FILE" --out "$NEW_BUNDLES"
```

[生成器](../../../scripts/database_cluster.py)不连接主机。`authority/` 保存四套独立 CA 和 `accounts.json`，仅离线保管。`superuser`、`replication` 和 `rewind` 分别用于 postgres、stream_repl 和 rewind_user。不要向应用分发这些账号。加密传送各自的节点目录，主机上由 root 持有，目录 0700，不传整个输出树。应用只接收 `clients/`，包含入口环境和 PostgreSQL 公共根证书。

## 3. 首次部署顺序

每台服务器安装 Docker Engine、Compose 插件，把 [compose.yml](../../../docker/cluster/compose.yml) 和主站需要的 [compose.voter.yml](../../../docker/cluster/compose.voter.yml) 放入 `/opt/mf-cluster`。在该目录创建 root 专用的 `.env`，填入 `CLUSTER_IMAGE` 镜像摘要、`CLUSTER_BUNDLE` 本机包路径、`CLUSTER_PG_VOLUME` 专用空目录，投票成员还需要 `CLUSTER_DCS_VOLUME` 独立空目录。所有路径使用绝对路径，检查磁盘实际挂载、属主、剩余空间和标签。不能指向原有数据目录。主机网络模式要求清单中的 IP 确实属于本机。

1. 在每台主站机的同一 Bash 会话定义下面的命令。仅对**首次建群的三个全新控制盘**执行一次显式初始化。尽快启动全部三个成员。不要把 `MF_INITIALIZE_DCS` 写入配置文件。

```bash
cd /opt/mf-cluster
voter_compose() { docker compose -f compose.yml -f compose.voter.yml "$@"; }
voter_compose config --quiet
MF_INITIALIZE_DCS=yes voter_compose up -d etcd
```

2. 核对三个成员集群 ID 一致、各端点健康且恰有一个 etcd leader。以下操作取本机清单 IP。确认集群稳定后，**逐台**执行无初始化标志的 `voter_compose up -d etcd`，每台恢复健康再继续。这样下次丢失控制盘会中止启动。已有集群损坏时先保全现场，按成员替换或灾备流程恢复，不要重新初始化。

```bash
: "${NODE_IP:?use the local voter IP}"
cluster_etcdctl() {
  voter_compose exec -T -u postgres etcd etcdctl \
    --endpoints="https://$NODE_IP:2379" --cacert=/etc/cluster/pki/etcd-ca.crt \
    --cert=/etc/cluster/pki/etcd-server.crt --key=/etc/cluster/pki/etcd-server.key "$@"
}
cluster_etcdctl endpoint health --cluster
cluster_etcdctl endpoint status --cluster -w table
```

3. 三台主站均执行 `voter_compose up -d db proxy`。异地只执行 `docker compose -f compose.yml up -d db`。在主站核对下列状态。需要一个 Leader、一台本地 Sync Standby、另一台本地副本和一台异地副本，全部正常回放。主机健康检查只证明本地 PostgreSQL 可连接。另从允许的应用网段逐一检查三个写入口。

```bash
voter_compose exec -T -u postgres db patronictl -c /etc/cluster/patroni.yml list -f tsv
voter_compose exec -T -u postgres db patronictl -c /etc/cluster/patroni.yml show-config
```

4. 确认当前主库，在该机设置 `DB_MEMBER=$(voter_compose ps -q db)`，按[物理归档手册](cluster-recovery.md)执行 `init`、`full`、`status`、`verify` 并独立记录原系统标识。三台主站安装 [service](../../../docker/cluster/database-backrest.service) 和 [timer](../../../docker/cluster/database-backrest.timer) 到 `/etc/systemd/system/`，检查 Docker 路径为 `/usr/bin/docker`。执行 `systemctl daemon-reload` 和 `systemctl enable --now database-backrest.timer`，检查定时任务日志和首次恢复实测结果。每五分钟判断是否到期，备库跳过，切换后新主按仓库记录接续。

## 4. 应用接入与值守

- 集群只创建基础 PostgreSQL 实例。先创建业务库、对象所有者、受限应用角色和逻辑备份角色，检查扩展、权限及 [schema 模式](schema-migration.md)。原有系统迁入前要有可回退备份、停写窗口、数据核对和单写切换计划。禁止将生产原卷挂到新集群。
- 使用[集群客户端覆盖文件](../../../docker/docker-compose.cluster-client.yml)和支持 `!override` 的 Compose。按[连接说明](cluster-clients.md)提供公共 CA 绝对路径 `CLUSTER_CA_FILE`、`clients/client.env` 及发布、备份、监控的私有配置。单独指定迁移 `POSTGRES_USER`、应用 `APP_DB_USER` 和逻辑备份 `BACKUP_DB_USER` 及其口令。先在独立应用项目校验合并结果，核对账户分权与 `DATABASE_SCHEMA_MODE`。使用前确认宿主进程环境没有覆盖清单值。

```bash
: "${RELEASE_ENV:?provide the private release environment}"
: "${CLIENT_ENV:?provide the generated client.env}"
cluster_app() {
  docker compose --env-file "$RELEASE_ENV" --env-file "$CLIENT_ENV" \
    -f docker/docker-compose.release.yml -f docker/docker-compose.database.yml \
    -f docker/docker-compose.cluster-client.yml "$@"
}
cluster_app --profile maintenance config --quiet
cluster_app --profile maintenance config --services
```

- 确认清单中不包含旧 `postgres`、`database-disk`，禁止启用 `legacy-database` 或全部 profile。覆盖文件不会关闭以前启动的容器。仅在已完成备份核对和授权的维护窗口运行 `cluster_app --profile maintenance run --rm migrate`，验收成功后再用 `cluster_app up -d` 接入。验证业务读写、备份、权限、会话重连和各租户关键数据。保留原站隔离副本，切换后不能将旧站直接切回。
- 多地址和 `DATABASE_DR_MEMBER` 启用同步备库、指定异地回放、WAL 归档及可见性告警，连续两次异常触发。默认最低备库总数 2，回放阈值由 `DATABASE_REPLAY_LIMIT_MIB` 控制，另对异地成员独立检查。统计需要 `pg_read_all_stats`，只授予允许跨库查看统计的受控身份。权限不足时按观测缺失处理，详见[告警接入](observability.md)。
- 集群模式停用原单机磁盘采样。独立监控每台主机可用空间、复制槽保留和失效、归档队列、备份新鲜度、etcd 多数派、证书有效期和写入口可用性。应用和主库同时失联时必须有站外告警。默认复制槽 WAL 上限 4 GiB，结合峰值 WAL 速率及最长可中断时间校准。超出保留窗口需在确认唯一主库后重建副本。
- 计划维护逐台进行，先检查三票和同步状态。维护主库前用受控 `patronictl switchover` 切换至合格本地同步备库，确认写入口、回放和归档再继续。旧主自动回退失败时保留原卷、时间线和日志，隔离后重建新副本。禁止为恢复可用性删除 DCS 键或手工开放异地写入口。
- 叶证书有效期 365 天。提前使用[签发模块](../../../scripts/cluster_pki.py)的 `issue`，传入新的私有空目录、已验证的原清单地址映射、三个入口 IP 和原离线 `authority` 目录。只轮换节点的 `pki/`，逐台重建对应容器使临时文件重新加载，复验客户端和集群连接。不得重新执行初始生成器覆盖原有账号或集群标识。定期独立备份清单、密钥、etcd 快照并演练取回。

## 5. 整站损失时的恢复顺序

1. **停止业务写入并独立确认旧站隔离。** 由站外管理面阻断原写入口、应用和维护身份，隔离旧主的计算、存储与返回路径，禁止旧集群自行恢复对外服务。保留时间、操作者与独立核验证据。仅凭心跳丢失不能接管。记录异地副本回放位置、可用 WAL 末尾与最近一次业务确认的事务。保留异地副本，不直接提升。
2. 在专用网络通过[隔离恢复配置](../../../docker/cluster/compose.recovery.yml)启动 `docker compose -f compose.recovery.yml up -d recovery`。设置一致的镜像、`CLUSTER_RECOVERY_CONFIG` 只读身份目录及 `CLUSTER_RECOVERY_VOLUME` 新空卷。宿主防火墙仅放行恢复仓库和必要的解析，禁止访问应用和集群。按[恢复流程](cluster-recovery.md)核对仓库、系统标识及 WAL，选择最新连续点或误操作前时间点，检查实际回放终点。异地副本领先归档时先封存并评估差异，不能默许丢失。
3. 在替代站点按第 2、3 节新建独立主站和异地副本。使用新集群名、私钥、账号、控制盘、数据库盘与独立仓库前缀。业务入口保持关闭。提前建立目标角色、扩展和空库。逐库从隔离恢复实例的 `/recovery/socket` 使用 `pg_dump -Fc --no-owner --no-acl` 导出，经受保护通道传至新主机。校验传输完整性，在新库使用 `pg_restore --single-transaction --exit-on-error --no-owner --no-acl --no-tablespaces` 导入。确认两端退出码，按经审计清单重新设置对象归属、权限、默认权限、序列及表空间。大库应预演所需空间、传输和事务时长。
4. 对账租户、订单、流程、历史、审计、迁移版本和关键约束，分别恢复附件、对象存储、Neo4j、归档目录及外部依赖。核对恢复时间点一致性、流水缺口和可能重复的外部调用。验证新主唯一、同步副本和异地副本正常、测试写入、备份与隔离回读通过。**记录实际数据损失窗口和用时，经业务与运维批准后**，启用新站 CA 与入口，重建连接池并逐步开放写流量。
5. 如果尚未在新站接受业务写入且旧站被证明完整，可经审批恢复唯一的旧写入口。一旦新站已接收写入，旧站须保持隔离。回迁按新的数据源重建、追平、核对后做计划切换。归档切换记录和未确认事务的处理结果。

## 6. 隔离演练

在无生产数据的专用 Docker 主机执行。先按第 2 节构建本地镜像，选择两个未使用的私网 /24。脚本新建临时密钥、内部网络和卷，只写合成见证表，使用加密本地仓库，结束时清理自己的项目。请为两套集群预留资源。禁止使用实际节点清单或连接生产 Docker 上下文。

```bash
python3.11 scripts/cluster_drill.py --image mf-pg-cluster:acceptance \
  --subnet 172.30.211.0/24 --recovery-subnet 172.30.210.0/24
```

验收须包含断开旧主网络、自动选主、旧主本地断写核实、TLS 重新提交、原主回归、异地回放、失去多数派、指定时刻与最新恢复、停旧站和重建新站。任何失败均停止放行。上线前还要实测物理机冻结、跨机房中断、真实对象权限、删除保护、目标数据量下的恢复时间和回切。保留演练记录，配置和版本变化后重测。

配置依据见 [Patroni 同步模式](https://patroni.readthedocs.io/en/latest/replication_modes.html)、[硬件 watchdog](https://patroni.readthedocs.io/en/latest/watchdog.html)、[REST 角色探测](https://patroni.readthedocs.io/en/latest/rest_api.html) 和 [etcd 集群引导](https://etcd.io/docs/v3.6/op-guide/clustering/)。
