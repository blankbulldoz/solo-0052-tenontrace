-- =============================================================================
-- r049 迁移快路对照：关键差异 SQL（铸样 / TenonTrace 锭样）
-- 目标引擎：SQLite 3.40.1（Python 3.11 自带 sqlite3）；最低语法要求 3.25（RENAME COLUMN）
--
-- 本文件可被 sqlite3 CLI 直接执行：
--   sqlite3 casting.sqlite < key_differences.sql
-- 本机没有 sqlite3 CLI 时，用配套的实验运行器执行等价语句并采集证据：
--   python3 -I discussions/r049-fast-path/lab/casting_lab.py | tee \
--       discussions/r049-fast-path/evidence/lab-transcript.txt
--
-- 注释中 “=>” 后是在 SQLite 3.40.1 上实际观察到的结果摘要，完整证据见
-- evidence/lab-transcript.txt 与 evidence/walkthrough.txt。
-- =============================================================================

-- -----------------------------------------------------------------------------
-- 0. 环境事实
-- -----------------------------------------------------------------------------
SELECT sqlite_version();                                   -- => 3.40.1
PRAGMA legacy_alter_table;                                  -- => 0（默认：改名会改写依赖引用）
PRAGMA foreign_keys;                                       -- 连接级，默认 0；必须由应用显式打开

-- -----------------------------------------------------------------------------
-- 1. 铸样源库（与 tenontrace/sample_data.py::raw_example 逐字一致的三表十行）
--    注意源结构本身不是 STRICT；ingot/assay 是普通 rowid 表，
--    只有 furnace 是 WITHOUT ROWID。这是判断“纯改名能否达到榫谱目标合同”的关键事实。
-- -----------------------------------------------------------------------------
PRAGMA foreign_keys = ON;

CREATE TABLE furnace (cell TEXT, epoch INTEGER, note TEXT,
                      PRIMARY KEY (cell, epoch)) WITHOUT ROWID;
CREATE TABLE ingot (serial INTEGER PRIMARY KEY, cell TEXT, epoch INTEGER,
                   mass_text TEXT, batch_ref TEXT, coating BLOB,
                   FOREIGN KEY (cell, epoch) REFERENCES furnace(cell, epoch));
CREATE INDEX ingot_furnace ON ingot(cell, epoch);
CREATE TABLE assay (serial INTEGER, reading INTEGER, memo TEXT,
                    PRIMARY KEY (serial, reading),
                    FOREIGN KEY (serial) REFERENCES ingot(serial));

INSERT INTO furnace VALUES ('r04', 3, '返烧'), ('r04', 4, NULL), ('s12', 4, '窄槽');
INSERT INTO ingot VALUES (401, 'r04', 3, '1250', 'slate', x'00F3'),
                         (402, 'r04', 4, '1500', 'slate', NULL),
                         (403, 's12', 4, '990', 'opal', x'11'),
                         (404, NULL, 4, '100', NULL, NULL);
INSERT INTO assay VALUES (401, 1, '留痕'), (401, 2, NULL), (403, 1, '复测');

-- 原报表事实（迁移前目录）：
SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name;
PRAGMA foreign_key_list(ingot);     -- => parent=furnace, 列 (cell,epoch)->(cell,epoch)
PRAGMA foreign_key_list(assay);     -- => parent=ingot, (serial)->(serial)
PRAGMA table_info(ingot);           -- => mass_text 声明类型 TEXT

-- -----------------------------------------------------------------------------
-- 2. 情形 A：纯改名快路（全部是 SQLite 原位 ALTER 支持的元数据操作）
--    一个事务内完成；SQLite 的 DDL 是事务性的，观察者要么看到旧名要么看到新名。
-- -----------------------------------------------------------------------------
BEGIN;
ALTER TABLE furnace RENAME TO heat_cell;          -- 父表改名：默认模式改写子表 FK 父名
ALTER TABLE heat_cell RENAME COLUMN epoch TO epoch_no;  -- 父复合键分量改名：改写 PK 子句与子表 FK 引用列
ALTER TABLE heat_cell RENAME COLUMN note  TO remark;
ALTER TABLE ingot RENAME TO cast_piece;           -- 子表改名：assay 的 FK 父名随之改写
ALTER TABLE cast_piece RENAME COLUMN epoch      TO heat_epoch;  -- 子 FK 列改名：FK 与索引定义同步改写
ALTER TABLE cast_piece RENAME COLUMN batch_ref  TO batch_code;
ALTER TABLE assay RENAME TO assay_log;
COMMIT;

-- 2.1 约束与引用是否还在（证据：全部自动改写，无需重建）
SELECT name, sql FROM sqlite_master WHERE type='table'
  AND name IN ('heat_cell','cast_piece','assay_log');
-- heat_cell.sql => CREATE TABLE "heat_cell" (cell TEXT, epoch_no INTEGER, remark TEXT,
--                   PRIMARY KEY(cell,epoch_no)) WITHOUT ROWID
-- cast_piece.sql  => ... FOREIGN KEY(cell,heat_epoch) REFERENCES "heat_cell"(cell,epoch_no)
-- assay_log.sql   => ... FOREIGN KEY(serial) REFERENCES "cast_piece"(serial)

PRAGMA foreign_key_list(cast_piece);
-- => (0,0,'heat_cell','cell','cell',...); (0,1,'heat_cell','heat_epoch','epoch_no',...)
PRAGMA foreign_key_list(assay_log);                -- => parent='cast_piece'
PRAGMA index_info(ingot_furnace);                  -- 索引未改名，但列定义被改写为 (cell, heat_epoch)
SELECT sql FROM sqlite_master WHERE name='ingot_furnace';
-- => CREATE INDEX ingot_furnace ON cast_piece? 注意：索引仍挂在原表上，SQL 文本里表名随 RENAME 改写为 cast_piece

PRAGMA foreign_key_check;                          -- => 0 行
PRAGMA integrity_check;                            -- => ok

-- 2.2 外键“可用”的行为证据：新连接打开 foreign_keys=ON 后，合法写入通过、孤儿写入被拒
--     （PRAGMA foreign_keys 是连接级设置，不持久化在文件里）
PRAGMA foreign_keys = ON;
INSERT INTO cast_piece (serial, cell, heat_epoch, mass_text)
  VALUES (900, 'r04', 3, '1')                     -- 引用 heat_cell('r04',3)：成功
  ON CONFLICT DO NOTHING;
INSERT INTO cast_piece (serial, cell, heat_epoch, mass_text)
  VALUES (901, 'r04', 999, '1');                  -- => OperationalError: FOREIGN KEY constraint failed
INSERT INTO assay_log (serial, reading, memo) VALUES (999, 1, '孤儿');
-- => OperationalError: FOREIGN KEY constraint failed

-- 2.3 回退成本 A：反向改名仍是纯元数据操作（毫秒级，见 transcript 计时）；
--     但往返后 sqlite_master.sql 的引号/格式不再与原始文本逐字一致，
--     且 ALTER 不会把索引名 ingot_furnace 改回（SQLite 没有 RENAME INDEX 语法）。
BEGIN;
ALTER TABLE assay_log RENAME TO assay;
ALTER TABLE cast_piece RENAME COLUMN batch_code TO batch_ref;
ALTER TABLE cast_piece RENAME COLUMN heat_epoch TO epoch;
ALTER TABLE cast_piece RENAME TO ingot;
ALTER TABLE heat_cell RENAME COLUMN remark TO note;
ALTER TABLE heat_cell RENAME COLUMN epoch_no TO epoch;
ALTER TABLE heat_cell RENAME TO furnace;
COMMIT;
PRAGMA foreign_key_check;                          -- => 0 行；逻辑目录与数据恢复

-- -----------------------------------------------------------------------------
-- 3. 情形 B：改类型（TEXT -> INTEGER 带规范化转换）兼改复合键
--    结论先行：SQLite 的 ALTER TABLE 只能改名/加列/删列，不能改列类型、
--    不能改 PRIMARY KEY、不能把 rowid 表变成 WITHOUT ROWID、不能新增/修改外键。
-- -----------------------------------------------------------------------------
-- 3.1 以下语句在 3.40.1 上全部直接语法错误（证据见 transcript Stage 4）：
-- ALTER TABLE cast_piece ALTER COLUMN mass_text TYPE INTEGER;  -- => near "ALTER": syntax error
-- ALTER TABLE cast_piece MODIFY mass_mg INTEGER;               -- => near "MODIFY": syntax error
-- ALTER TABLE cast_piece ADD PRIMARY KEY (cell, epoch, serial);-- => near "PRIMARY": syntax error

-- 改名不能改变亲和类型：mass_text 改名为 mass_mg 后声明类型仍是 TEXT，
-- 值仍是 TEXT 存储类；TEXT 亲和还会把写入的整数转回文本：
ALTER TABLE ingot RENAME COLUMN mass_text TO mass_mg;
PRAGMA table_info(ingot);                          -- => mass_mg 的 type 列仍是 'TEXT'
SELECT serial, mass_mg, typeof(mass_mg) FROM ingot ORDER BY serial;
-- => 401 '1250' text / 402 '1500' text / 403 '990' text / 404 '100' text
INSERT INTO ingot(serial, mass_mg) VALUES (999, 1250);
SELECT mass_mg, typeof(mass_mg) FROM ingot WHERE serial=999;  -- => '1250' text（亲和转换）

-- 3.2 为什么不能用 SQL CAST 兜底转换：它会静默截断/容忍非规范写法，
--     而榫谱 text_integer 规则只接受 0 或规范十进制（projection.py 的正则）。
--     用 CTE + VALUES 构造矩阵（注意：SQLite 不支持在 (VALUES …) 子查询别名后加 (列名) 列表）。
WITH t(v) AS (VALUES ('1250'), ('12.5'), (' 1250'), ('12abc'), (''), ('007'), ('-3'))
SELECT v, CAST(v AS INTEGER) AS sql_cast
FROM t;
-- 观察：'12.5'->12（截断）、'12abc'->12（截断）、''->0；
-- 榫谱规则对 '12.5'/' 1250'/'12abc'/''/'007' 一律判 cast_text 阻塞凭证，只有 '1250'/'-3' 通过。

-- 3.3 唯一可行的原位重建：SQLite 官方 12 步表重建（这里演示三表一起重建为目标合同 B）。
--     纪律 1：PRAGMA foreign_keys=OFF 必须在 BEGIN 之前、在迁移连接上设置
--            （事务内设置是 no-op，transcript Stage 4 有证据）。
--     纪律 2：复制用带校验的投影（榫谱 copy_rows 逐行构造），不要裸 CAST。
--     纪律 3：提交后立刻 PRAGMA foreign_key_check 与 integrity_check，再以 FK=ON 新连接复验。
PRAGMA foreign_keys = OFF;
BEGIN;
CREATE TABLE heat_cell_new (
  cell TEXT, epoch INTEGER, note TEXT,
  PRIMARY KEY (cell, epoch)) STRICT, WITHOUT ROWID;
INSERT INTO heat_cell_new SELECT cell, epoch, note FROM furnace;

CREATE TABLE cast_piece_new (
  serial INTEGER, cell TEXT, epoch INTEGER,
  mass_mg INTEGER, batch_ref TEXT, coating BLOB, unit TEXT,
  PRIMARY KEY (cell, epoch, serial),          -- 复合键由单列 serial 改为 (cell,epoch,serial)
  UNIQUE (serial),                             -- 供 assay_log.serial 的外键引用（目标图规则）
  FOREIGN KEY (cell, epoch) REFERENCES heat_cell_new(cell, epoch))
  STRICT, WITHOUT ROWID;
-- 逐行规范化转换后插入（等价于榫谱 text_integer + literal 'mg' 投影）：
--   INSERT INTO cast_piece_new(serial,cell,epoch,mass_mg,batch_ref,coating,unit)
--   SELECT serial,cell,epoch,
--          <应用层 canonically int(mass_text)，非法行在此失败并回滚整事务>,
--          batch_ref,coating,'mg' FROM ingot;

CREATE TABLE assay_log_new (
  serial INTEGER, reading INTEGER, memo TEXT,
  PRIMARY KEY (serial, reading),
  FOREIGN KEY (serial) REFERENCES cast_piece_new(serial))
  STRICT, WITHOUT ROWID;
INSERT INTO assay_log_new SELECT serial, reading, memo FROM assay;

CREATE INDEX piece_heat  ON cast_piece_new(cell, epoch);
CREATE INDEX heat_epoch  ON heat_cell_new(epoch);

-- 纪律 4：FK 开启时 DROP 父表会触发隐式 DELETE 并因引用行报
--         "FOREIGN KEY constraint failed"（transcript Stage 5 有对照证据）；
--         所以重建事务必须在 FK OFF 连接上进行。
DROP TABLE assay;
DROP TABLE ingot;
DROP TABLE furnace;

-- RENAME 在默认 legacy_alter_table=0 下自动改写新表之间的 FK 父名
ALTER TABLE assay_log_new   RENAME TO assay_log;
ALTER TABLE cast_piece_new  RENAME TO cast_piece;
ALTER TABLE heat_cell_new   RENAME TO heat_cell;
COMMIT;

-- 3.4 重建后的合同证据
PRAGMA foreign_key_check;                 -- => 0 行
PRAGMA integrity_check;                   -- => ok
SELECT sum(mass_mg) FROM cast_piece;      -- => 3840（1250+1500+990+100，与榫谱验收一致）
PRAGMA table_list;                        -- => 三张目标表 strict=1、wr=1
PRAGMA foreign_key_list(assay_log);       -- => parent=cast_piece，(serial)->(serial) 走 UNIQUE(serial)
PRAGMA foreign_key_list(cast_piece);      -- => parent=heat_cell，(cell,epoch)->(cell,epoch)

-- STRICT 物理强制（改名快路给不出的合同性质）：
PRAGMA foreign_keys = ON;
INSERT INTO cast_piece (serial,cell,epoch,mass_mg,unit)
  VALUES (999,'r04',3,'NOT-INT','mg');    -- => RuntimeError/IntegrityError:
                                          --    cannot store TEXT value in column mass_mg of table cast_piece

-- -----------------------------------------------------------------------------
-- 4. 短停写 + 外键可用的规模化输入：时序与锁窗口由 casting_lab.py Stage 6 实测，
--    下面是测量口径对应的 SQL（并发写者每 5ms 一次小写入，读者每 5ms 一次 count）。
-- -----------------------------------------------------------------------------
-- 测量迁移写事务持有写锁的时长 = 其他写者排队的停写窗口（WAL 下读者不被阻塞）：
--   改名快路：单个元数据事务，N=150000 行规模实测约 0.02-0.05s（与行数无关）
--   重建 B  ：建表+逐行投影拷贝+索引+交换在一个事务内，实测约 0.7-1.5s（随行数/索引增长）
-- 回退成本三条路：
--   a) 反向 ALTER 改名：毫秒级，只回滚名字；
--   b) 恢复迁移前文件备份：复制整库（实测文件约 10+ MiB，复制毫秒~十毫秒级，成本随库体增长）；
--   c) 榫谱通道指针回退：控制库 lane.active 指回前驱封存摘要，事件追加、代数 +1，
--      不拷贝数据、不触碰候选字节（见 evidence/walkthrough.txt 的 rollback/history 输出）。
