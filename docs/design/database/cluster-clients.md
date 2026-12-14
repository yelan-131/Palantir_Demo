# PostgreSQL 集群客户端接入

后端、迁移和[逻辑备份](health.md)通过多个主站 HAProxy 入口连接当前写主库。入口使用相同端口，代理透传 PostgreSQL 的 TLS 握手。只有建立连接时会尝试其他入口。现有连接在切换时可能中断，应用不会重放中断的事务。

## 环境配置

按[集群手册](cluster.md)使用生成的三个私网入口 IP，替换下列示例。每个候选主库的服务器证书都需要覆盖全部入口地址。若使用 IP，需有对应的 IP SAN。将签发服务端证书的 CA 文件以只读方式挂载到下列绝对路径。禁止向客户端分发 CA 私钥。

| 服务 | 地址和端口 | 其他设置 |
| --- | --- | --- |
| 后端、迁移、审计和维护脚本 | `POSTGRES_HOST=10.40.1.10,10.40.2.10,10.40.3.10`，`POSTGRES_PORT=6432` | `DATABASE_BACKEND=postgresql`，沿用 `POSTGRES_DB`、`POSTGRES_USER`、`POSTGRES_PASSWORD`，按用途分配不同账号 |
| 逻辑备份进程 | `PGHOST=10.40.1.10,10.40.2.10,10.40.3.10`，`PGPORT=6432` | 沿用 `PGDATABASE`、`PGUSER`、`PGPASSWORD`，使用专用只读账号 |
| 隔离恢复目标 | 单独配置 `RESTORE_HOST`、`RESTORE_PORT` | 使用独立的 `RESTORE_USER` 和 `RESTORE_PASSWORD`。不可指向任意集群入口、主备节点或它们的别名 |

将 `PGSSLMODE=verify-full` 和 `PGSSLROOTCERT=/run/secrets/cluster_ca` 注入后端、迁移、维护脚本和逻辑备份的**进程环境**。单独写入仅供应用读取的配置文件无法让驱动加载 CA。多入口连接缺少上述配置、根证书文件或地址时拒绝建连。避免配置 `PGHOSTADDR` 和 `PGSERVICE` 等额外地址来源。名单不含端口、协议、用户名和路径。原单机部署可继续使用原有地址。

## 故障行为

- 后端与审计索引工具每个入口最多等待 3 秒建立新连接。只接受可写会话。每次建连独立选择入口，连接池借出前检查连接。认证错误不在其他入口重复尝试。
- Alembic 和升级前检查通过同步 libpq 使用相同的入口、证书和可写会话要求。独立异步维护脚本使用 [SQLAlchemy 的多地址 URL](https://docs.sqlalchemy.org/en/20/dialects/postgresql.html#asyncpg) 和 asyncpg 的整次连接超时，超时后请检查首个入口的网络连通性。
- `pg_dump` 指定 [libpq 的 primary 目标](https://www.postgresql.org/docs/16/libpq-connect.html#LIBPQ-CONNECT-TARGET-SESSION-ATTRS)，同时保留只读事务。隔离恢复目标不继承源库 TLS 配置、会话目标或连接重定向变量。物理归档另行配置。
- 变更前备份并保存旧配置。切换期间暂停迁移和手动维护。提交回执丢失时，先按业务流水号或唯一键核实结果，再决定是否补做。连接超时不是事务失败的证明。回退地址前确认旧目标仍是唯一合法写主库。
- 入口字符串参与审计归档的来源标识。变更入口或顺序前，须确认历史来源及归档目录。遇到 `source_mismatch` 时保留原有状态和归档，核实后为新来源建立独立目录。

## 验收

使用隔离环境，通过每个入口和完整列表分别执行以下只读检查。写入口应返回 `standby=false`、`read_only=off` 和 `ssl=true`。通过错误 CA 或不匹配的域名访问时连接应失败。阻断第一个入口，再从全新的连接池建立连接，确认其余入口仍可访问当前主库。模拟主库停机并完成选主后，重新核对数据、角色、连接池、备份和迁移状态。

```sql
SELECT pg_is_in_recovery() AS standby,
       current_setting('transaction_read_only') AS read_only,
       ssl, version
FROM pg_stat_ssl
WHERE pid = pg_backend_pid();
```

从后端目录运行 `python -m pytest -q tests/test_cluster_client.py tests/test_database_backup.py tests/test_audit_indexes.py`。默认使用模拟驱动与临时文件，不会创建或切换集群。
