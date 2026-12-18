# Superset 查询能力与边界

这份说明只记录会长期影响查询写法的事实。

## 可以直接执行

- `SELECT ...`
- `WITH ... SELECT ...`
- `EXPLAIN SELECT ...`
- 通过 `information_schema.tables` 查表
- 通过 `information_schema.columns` 查字段

## 当前连接不支持

- `SHOW`、`DESCRIBE`
- `CREATE TABLE`、`CREATE TABLE AS SELECT`（CTAS，即把一条查询结果直接建成新表）
- `INSERT`、`UPDATE`、`DELETE`、`MERGE`
- `DROP`、`ALTER`、`TRUNCATE`
- 多条 SQL 一次提交
- 需要数据库写权限的临时表或持久表

这些限制主要来自 Superset 中当前数据库连接的“只允许 SELECT”策略，不是 Python 脚本凭空加出的限制。脚本也会提前拦截明显的写入语句，以免浪费一次远程请求。

## 元数据查询替代写法

查表：

```sql
SELECT table_schema, table_name
FROM information_schema.tables
WHERE table_schema = '目标库名'
  AND table_name LIKE '%关键词%'
ORDER BY table_name
LIMIT 200
```

查字段：

```sql
SELECT table_schema, table_name, column_name, data_type
FROM information_schema.columns
WHERE table_schema = '目标库名'
  AND table_name = '目标表名'
ORDER BY ordinal_position
```

## 速度和数据量边界

- 同一次登录会话中的简单查询，通常明显快于每次重新登录。
- 会话复用只省去登录时间，不会让数据库中的大扫描本身变快。
- SQL Lab 同步接口会把完整 JSON 响应先放入内存；它不是无限量下载通道。
- 大查询首先通过缩小日期、产品、机构、字段和聚合层级来优化。
- `EXPLAIN SELECT`只代表当前 Superset 会话的计划；不能据此保证另一条 VDI/JDBC 连接会采用相同 JOIN 方式。
- 对 Presto 大表 JOIN，先过滤和缩窄字段，通常让大扫描侧在左、较小索引侧在右；若正式 VDI 运行出现广播侧内存超限，应检查实际计划并改用合适的分区策略。
- 若结果只是本地继续查看，保存 CSV 即可。
- 若必须在服务端长期保存超大中间结果，应转到有写权限、可审计的 VDI/数据库流程，不要先把上亿行拉到个人电脑。
- 当前使用同步旧接口 `/superset/sql_json/` 兼容现有部署；面向更多组织前应适配正式 `/api/v1/sqllab/execute/` API。
- SQL、CSV 和 manifest 不由 DPAPI 自动加密；只有密码和登录会话加密。
- 只使用组织批准的 Agent 和模型，并尽量只返回聚合结果和必要字段。

## 常见错误类别

| 类别 | 含义 | 应对 |
|---|---|---|
| `auth` | 登录失败或会话失效 | 检查账号密码，必要时重新运行 `auth` |
| `policy` | 语句类型不允许 | 改写为一条只读 `SELECT` |
| `sql` | SQL 语法错误 | 根据行号、列号修正 SQL |
| `object` | 表或字段不存在 | 用 `information_schema` 核对名称 |
| `permission` | 没有表或字段权限 | 缩小范围或申请权限 |
| `resource` | 内存、执行资源不足 | 减少扫描、字段、JOIN 或中间数据 |
| `timeout` | 查询超过等待时间 | 优化 SQL；不要靠长时间盲重试 |
| `network` | 无法连接服务 | 检查飞连/公司网络和域名访问 |
| `server` | Superset 或上游服务异常 | 保留 `query_id`，短暂重试或交给平台排查 |
