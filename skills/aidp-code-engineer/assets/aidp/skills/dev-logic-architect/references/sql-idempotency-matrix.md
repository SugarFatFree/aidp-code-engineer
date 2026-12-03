# SQL 脚本「只用普通 SQL」与各方言幂等语法能力表

> 本文件是**核心原则 12「历史 SQL 风格沿用」/ QR 检查项 18「SQL 脚本只用普通 SQL」子项**的判据全文与能力表(单一信源)。
> SKILL.md / `stack-db-mysql.md` / 检查项 18 只放指针,不复述全文。机器门:`scripts/check_sql_script_portability.py`(P1~P8)。
> `db_dialect` 由调用方传入(`dameng` / `mysql` / `postgresql` / `oracle`),SKILL 不自行推断;**每个方言的能力以下表「状态」列为准,未实测的不得当作已验证**。

## 一、四条规则(DDL/DML 脚本的统一写法)

1. **只用普通 SQL**:每条语句以分号结尾;**禁止** PL/SQL 匿名块(`BEGIN … END`、`DECLARE`),**禁止**独占一行的 `/`
   (那是 SQL*Plus / disql 的执行约定,不是标准 SQL,通用客户端会报错)。事务用的 `BEGIN;` / `BEGIN TRANSACTION;` 是普通 SQL,不在禁止范围。
2. **幂等优先用数据库自带语法**(`IF NOT EXISTS` / `IF EXISTS`),**不用**「查数据字典 + `EXECUTE IMMEDIATE`」。
   具体哪个方言支持哪条语法,**只看下表**,并区分「实测过」与「文档所述」。
3. **不支持 `IF EXISTS` 的语句**(如 `DROP CONSTRAINT`)放在脚本**末尾**,旁边注释写明「重复执行报不存在可忽略」。
4. **需要中止或校验的逻辑不用 `RAISE_APPLICATION_ERROR`**:改为「**应返回 0 行的核对查询** + 带 `NOT EXISTS(冲突条件)` 保护的 `UPDATE`」,
   脚本头写明「冲突时不会报错,必须先看核对结果」(`NOT EXISTS` 保护的 UPDATE 冲突时是**静默跳过**,不先看核对查询会把「没改成」当成「改成了」)。

## 二、幂等语法能力表

状态三值:**实测过**(在真实库上执行通过,依据列写来源与日期)/ **文档所述**(只见于官方文档或经验,**未实测**,不得当作已验证)/ **实测不可用**(真实库上报错)。

| db_dialect | 语法 | 状态 | 依据/日期 |
| :- | :- | :- | :- |
| dameng(DM8) | `CREATE INDEX IF NOT EXISTS` | 实测过 | 下游反馈 2026-12 |
| dameng(DM8) | `ALTER TABLE … ADD COLUMN IF NOT EXISTS` | 实测过 | 下游反馈 2026-12 |
| dameng(DM8) | `DROP INDEX IF EXISTS` | 实测过 | 下游反馈 2026-12 |
| dameng(DM8) | `ALTER TABLE … DROP CONSTRAINT IF EXISTS` | 实测不可用 | 下游反馈 2026-12:语法错误;改为置于脚本末尾的 `DROP CONSTRAINT <名>` + 注释「重复执行报不存在可忽略」 |
| dameng(DM8) | `CREATE TABLE IF NOT EXISTS` | 文档所述 | 官方文档,未实测 |
| mysql | `CREATE TABLE IF NOT EXISTS` / `DROP TABLE IF EXISTS` | 文档所述 | 官方文档,未实测 |
| mysql | `ALTER TABLE … ADD COLUMN IF NOT EXISTS`、`CREATE INDEX IF NOT EXISTS` | 文档所述 | 各版本/分支(MySQL 与 MariaDB)支持情况不一,本仓未实测;⚠️ 仓内历史示例写过该语法,不代表已验证;未实测的目标库一律降级为核对查询 |
| postgresql | `CREATE TABLE / CREATE INDEX / ALTER TABLE … ADD COLUMN … IF NOT EXISTS` | 文档所述 | 官方文档,未实测 |
| postgresql | `DROP INDEX IF EXISTS`、`ALTER TABLE … DROP CONSTRAINT IF EXISTS` | 文档所述 | 官方文档,未实测(P6 因此在 `--db postgresql` 时放行) |
| oracle | `IF [NOT] EXISTS`(DDL) | 文档所述 | 支持情况随版本而异,本仓未实测;未确认版本时一律走「核对查询」 |

## 三、使用规则

- **未实测不得当作已验证**:「文档所述」只能作为候选写法;设计里引用它时须同处标注「文档所述·未实测」,并在 Module E 登记待实测项(同核心原则 30:没有证据的结论是「未验证假设」)。
- **不确定时降级为「核对查询」**:拿不准某方言是否支持某条幂等语法,就写成「应返回 0 行的核对查询 + 带 `NOT EXISTS` 保护的 `UPDATE`」,不要臆造语法、更不要退回匿名块。
- **新增实测结论**只能追加行并写明来源与日期;⛔ 不得把「文档所述」行改成「实测过」而不写实测记录。
- 本表是**能力表**不是示例库:各方言完整建表规范见对应 `stack-db-*.md`。

## 四、示例

**正例 1:普通 SQL + 内置幂等语法 + 不支持 IF EXISTS 的语句置末尾(DM8)**

```sql
-- 全部为普通 SQL,每条以分号结尾;幂等靠数据库自带 IF [NOT] EXISTS
CREATE INDEX IF NOT EXISTS idx_order_user ON t_order (user_id);
ALTER TABLE t_order ADD COLUMN IF NOT EXISTS remark VARCHAR(600);
COMMENT ON COLUMN t_order.remark IS '备注(前端限制 200 字符,DB 冗余 3×)';
DROP INDEX IF EXISTS idx_order_old;
-- 以下语句不支持 IF EXISTS,置于脚本末尾;重复执行报不存在可忽略
ALTER TABLE t_order DROP CONSTRAINT fk_order_legacy;
```

**正例 2:需要校验时——核对查询 + `NOT EXISTS` 保护的 UPDATE**

```sql
-- 冲突时不会报错,必须先看核对结果:下面第一条查询应返回 0 行,否则先处理冲突再执行 UPDATE
SELECT code, COUNT(*) AS cnt FROM t_dict WHERE code IN ('A', 'B') GROUP BY code HAVING COUNT(*) > 1;
UPDATE t_dict SET code = 'B'
 WHERE code = 'A'
   AND NOT EXISTS (SELECT 1 FROM t_dict x WHERE x.code = 'B');
```

**反例(⛔ 以下全部是被禁写法;围栏首行的 `-- ❌` 标记使硬门豁免整块,且豁免块数会在 `--json` 的 `exempt_blocks` 里始终可见)**

```sql
-- ❌ 反例 1:PL/SQL 匿名块 + 查数据字典 + EXECUTE IMMEDIATE 实现「幂等」,并以独占一行的 / 收尾
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM user_indexes WHERE index_name = 'IDX_ORDER_USER';
  IF n = 0 THEN
    EXECUTE IMMEDIATE 'CREATE INDEX idx_order_user ON t_order (user_id)';
  END IF;
END;
/
```

```sql
-- ❌ 反例 2:用 RAISE_APPLICATION_ERROR 中止
BEGIN
  RAISE_APPLICATION_ERROR(-20001, '存在冲突数据');
END;
```

```sql
-- ❌ 反例 3:DM8 不支持 DROP CONSTRAINT IF EXISTS(实测语法错误)
ALTER TABLE t_order DROP CONSTRAINT IF EXISTS fk_order_legacy;
```
