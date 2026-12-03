# SQL 方言能力表（部署 SQL 的幂等写法，约定 37.3-11）

> 部署 SQL（`sql/增量/` 与 `sql/全量/`）只用**普通 SQL**：每条语句以分号结尾，不含 PL/SQL 匿名块、不含独占一行的 `/`，让任何客户端（管理工具 / 命令行 / DBeaver / Navicat / JDBC 逐条执行）都能直接跑。
> 幂等优先用**数据库自带语法**，不用「查字典 + 块」。本表登记各数据库的可用写法，是 `release_baseline_check.py`「普通SQL」与建表幂等判据的依据。

## 怎么读这张表

每个单元格 = **结论 · 证据等级**：

| 证据等级 | 含义 | 可否当作已验证 |
| :- | :- | :-: |
| **下游实测** | 真实下游项目在该库上执行过，结论来自实际结果 | ✅ |
| **文档所述** | 来自数据库官方文档（链接见下），**本仓与下游均未实测** | ❌ 不得当成已验证 |
| **未知** | 没有可靠依据 | ❌ 按「无法幂等」处理 |

⛔ 没实测过的格子一律写「文档所述」或「未知」，**不得自行改成「下游实测」**；下游在真实库上跑过后，才把对应格子改成「下游实测」并写明库版本与日期（写在项目自己的 `建表说明.md`，不回写本表）。

## 能力表

| 写法 | 达梦 DM8 | PostgreSQL | MySQL / MariaDB | Oracle（23ai 之前） |
| :- | :- | :- | :- | :- |
| `CREATE TABLE IF NOT EXISTS` | 可用 · 下游实测 | 可用 · 文档所述 | 可用 · 文档所述 | 不可用 · 文档所述 |
| `CREATE [UNIQUE] INDEX IF NOT EXISTS` | 可用 · 下游实测 | 可用 · 文档所述 | MariaDB 可用、MySQL 不可用 · 文档所述 | 不可用 · 文档所述 |
| `ALTER TABLE … ADD COLUMN IF NOT EXISTS` | 可用 · 下游实测 | 可用 · 文档所述 | MariaDB 可用、MySQL 不可用 · 文档所述 | 不可用 · 文档所述 |
| `DROP INDEX IF EXISTS` | 可用 · 下游实测 | 可用 · 文档所述 | MariaDB 可用、MySQL 不可用 · 文档所述 | 不可用 · 文档所述 |
| `ALTER TABLE … DROP CONSTRAINT IF EXISTS` | **不可用（语法错误）· 下游实测** | 可用 · 文档所述 | MariaDB 可用、MySQL 未知 | 不可用 · 文档所述 |
| `ALTER TABLE … DROP CONSTRAINT`（无 IF EXISTS） | 重复执行错误码需目标库核实 · 未测量 | 可用，重复执行报错 · 文档所述 | 因版本而异 · 未知 | 可用，重复执行报错 · 文档所述 |

> Oracle 19c 的建表语法不含 `IF NOT EXISTS`；其它 Oracle 版本须逐版本核对，不能把 DM8 结论外推。检查器对 `oracle` / `oracle19c` 等未确认版本不判已满足普通 SQL 幂等。表中「可用」仅表示该语法候选，不证明对象定义、事务或重复执行结果一致。

文档依据（均未在本轮真实库测量）：[PostgreSQL CREATE TABLE](https://www.postgresql.org/docs/current/sql-createtable.html)、[CREATE INDEX](https://www.postgresql.org/docs/current/sql-createindex.html)、[ALTER TABLE](https://www.postgresql.org/docs/current/sql-altertable.html)、[DROP INDEX](https://www.postgresql.org/docs/current/sql-dropindex.html)；[MySQL 8.0 CREATE TABLE](https://dev.mysql.com/doc/refman/8.0/en/create-table.html)、[CREATE INDEX](https://dev.mysql.com/doc/refman/8.0/en/create-index.html)、[ALTER TABLE](https://dev.mysql.com/doc/refman/8.0/en/alter-table.html)；[MariaDB ALTER TABLE](https://mariadb.com/kb/en/alter-table/)、[CREATE INDEX](https://mariadb.com/kb/en/create-index/)、[DROP INDEX](https://mariadb.com/kb/en/drop-index/)；[Oracle 19c CREATE TABLE](https://docs.oracle.com/en/database/oracle/oracle-database/19/sqlrf/CREATE-TABLE.html)。DM8 的四项可用与一项不可用均来自本次用户转述的下游实测，本仓没有复测环境。

## 用法

1. **能用自带幂等语法就用**（上表「可用」格），写在普通语句里，一条语句一个分号。
2. **表里是「不可用」或「未知」的写法 = 无法幂等**：该语句放在**脚本末尾**，上方注释写明「重复执行报不存在可忽略」（约定 37.3-11）。⛔ 不得藏进 `BEGIN … END;` 块、不得靠「先查字典再 `EXECUTE IMMEDIATE`」伪装成幂等——块在逐条执行的客户端里整体报错，本身就是缺陷。
3. **需要中止或校验的逻辑**（原来用 `RAISE_APPLICATION_ERROR` 的）：改成「应返回 0 行的核对查询 + 带 `NOT EXISTS(冲突条件)` 保护的 `UPDATE`」。有冲突时**不修改任何行**；脚本头必须写明「冲突时不会报错，必须先看核对结果」（与原行为的差异：原来冲突即报错中止，现在冲突静默不改行，靠核对查询的结果判断）。与约定 37.3-10 一致：脚本里不放「占位值拒绝执行」之类的 `RAISE`。
4. **确需存储过程 / 触发器**（对象本身必须用块）：脚本内加注释 `-- sql-plain-exempt: <理由>` 显式豁免，报告会列出；所有匿名块（包括 DML / 校验块）**不可豁免**；存储对象专用脚本须单独由支持该对象语法的工具执行，不能送入通用分号执行器。
5. 发布期可在**用户授权的参照库**上逐条执行验证（约定 37.3-13，缺省关闭）；验证结果写进 `建表说明.md`，没有可用库则写「未执行 / 部署前须验证」。
