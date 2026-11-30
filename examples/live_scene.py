"""可重复的活库追平现场。

这是工作台之外的「白天还在写的 SQLite 库」：一个文件级源库，演练期间持续接收
写事务。工作台只在 freeze_snapshot() 时通过 SQLite 备份接口拿到毫秒级一致快照，
模拟只够核对尾部变更的短暂停写入。事务一在单事务内同时更换 furnace 复合键与
ingot 的对应引用（延迟外键），事务二删除一行；第三个事务用于超过封口预算的现场。
"""
import sqlite3
from pathlib import Path

from tenontrace.engine import image_connection

SCHEMA = '''
PRAGMA foreign_keys=ON;
CREATE TABLE furnace (cell TEXT, epoch INTEGER, note TEXT,
                      PRIMARY KEY (cell, epoch)) WITHOUT ROWID;
CREATE TABLE ingot (serial INTEGER PRIMARY KEY, cell TEXT, epoch INTEGER,
                    mass_text TEXT, batch_ref TEXT, coating BLOB,
                    FOREIGN KEY (cell, epoch) REFERENCES furnace(cell, epoch)
                    DEFERRABLE INITIALLY DEFERRED);
CREATE INDEX ingot_furnace ON ingot(cell, epoch);
CREATE TABLE assay (serial INTEGER, reading INTEGER, memo TEXT,
                    PRIMARY KEY (serial, reading),
                    FOREIGN KEY (serial) REFERENCES ingot(serial) DEFERRABLE INITIALLY DEFERRED);
'''

SEED = '''
INSERT INTO furnace VALUES ('r04', 3, '返烧'), ('r04', 4, NULL), ('s12', 4, '窄槽');
INSERT INTO ingot VALUES (401, 'r04', 3, '1250', 'slate', x'00F3'),
                         (402, 'r04', 4, '1500', 'slate', NULL),
                         (403, 's12', 4, '990', 'opal', x'11'),
                         (404, NULL, 4, '100', NULL, NULL);
INSERT INTO assay VALUES (401, 1, '留痕'), (401, 2, NULL), (403, 1, '复测');
'''

# 事务一：同一事务内换掉炉格复合键 (r04,3)->(r05,7)，并同步移动铸件引用。
TX_KEY_SWAP = '''
BEGIN;
UPDATE furnace SET cell='r05', epoch=7 WHERE cell='r04' AND epoch=3;
UPDATE ingot SET cell='r05', epoch=7 WHERE cell='r04' AND epoch=3;
COMMIT;
'''

# 事务二：删除一笔铸件化验（先删子行，保持引用完整）。
TX_DELETE = '''
BEGIN;
DELETE FROM assay WHERE serial=401 AND reading=2;
COMMIT;
'''

# 事务三：封口预算之外的额外写入，旧库始终可继续写。
TX_EXTRA = '''
BEGIN;
INSERT INTO furnace VALUES ('t90', 9, '预算外炉格');
COMMIT;
'''


class LiveSource:
    def __init__(self, path):
        self.path = Path(path)
        self.db = sqlite3.connect(self.path)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        self.db.executescript(SEED)
        self.db.commit()

    def run(self, script):
        self.db.executescript(script)

    def freeze_snapshot(self):
        """备份接口短冻结：得到事务一致的独立字节快照，随后立即放行写入。"""
        with image_connection() as mem:
            self.db.backup(mem)
            return mem.serialize()

    def snapshot_file(self, target):
        Path(target).write_bytes(self.freeze_snapshot())
        return target

    def close(self):
        self.db.close()
