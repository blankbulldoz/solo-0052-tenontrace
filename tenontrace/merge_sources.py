"""两个厂各自带来的 SQLite 快照：炉格、铸件与厂内/跨厂引用。

两个来源共享同一张关系形状（furnace / cast_piece），但各自有独立字节与摘要。
炉格主键是 (mill, cell, slot)，两厂都拥有炉格 (A,1)，靠 mill 区分共存。
铸件用 mark 描述引用去向：
  local  —— ref_mill 指向本厂，在合并炉格里按 (mill,cell,slot) 解析；
  cross  —— ref_mill 指向另一厂，必须命中另一厂炉格里的真实存根；
  legacy —— 一条没有厂标记的旧引用（ref_mill 为空），无法自动判定，进入裁决。
"""
from .engine import image_connection

MILLS = ("alpha", "beta")

_FURNACE_DDL = '''
    PRAGMA foreign_keys=ON;
    CREATE TABLE furnace (
        mill TEXT NOT NULL,
        cell TEXT NOT NULL,
        slot INTEGER NOT NULL,
        label TEXT,
        PRIMARY KEY (mill, cell, slot)
    ) WITHOUT ROWID;
    CREATE TABLE cast_piece (
        piece_id INTEGER PRIMARY KEY,
        mill TEXT NOT NULL,
        cell TEXT NOT NULL,
        slot INTEGER NOT NULL,
        ref_mill TEXT,
        mark TEXT NOT NULL,
        FOREIGN KEY (mill, cell, slot) REFERENCES furnace(mill, cell, slot)
    ) WITHOUT ROWID;
'''


def alpha_image():
    with image_connection() as db:
        db.executescript(_FURNACE_DDL)
        db.executemany("INSERT INTO furnace(mill,cell,slot,label) VALUES (?,?,?,?)", [
            ("alpha", "A", 1, "甲厂 A 格 1 位"),
            ("alpha", "B", 1, "甲厂 B 格 1 位"),
        ])
        db.executemany(
            "INSERT INTO cast_piece(piece_id,mill,cell,slot,ref_mill,mark) VALUES (?,?,?,?,?,?)", [
                # 本厂引用：绑甲厂 (alpha,A,1)
                (101, "alpha", "A", 1, "alpha", "local"),
                # 跨厂引用：指向乙厂炉格 (beta,B,1) 存根
                (102, "alpha", "B", 1, "beta", "cross"),
                # 没有厂标记的旧引用：ref_mill 为空，两厂都有 (A,1)，需要裁决
                (103, "alpha", "A", 1, None, "legacy"),
            ])
        return db.serialize()


def beta_image():
    with image_connection() as db:
        db.executescript(_FURNACE_DDL)
        db.executemany("INSERT INTO furnace(mill,cell,slot,label) VALUES (?,?,?,?)", [
            ("beta", "A", 1, "乙厂 A 格 1 位"),
            ("beta", "B", 1, "乙厂 B 格 1 位（跨厂存根）"),
            ("beta", "C", 1, "乙厂 C 格 1 位"),
        ])
        db.executemany(
            "INSERT INTO cast_piece(piece_id,mill,cell,slot,ref_mill,mark) VALUES (?,?,?,?,?,?)", [
                # 本厂引用
                (201, "beta", "A", 1, "beta", "local"),
                # 跨厂引用：指向甲厂炉格 (alpha,A,1)
                (202, "beta", "A", 1, "alpha", "cross"),
                (203, "beta", "C", 1, "beta", "local"),
            ])
        return db.serialize()


def stub_beta_image():
    """乙厂缺炉格 (B,1) 跨厂存根的版本：用于演示存根缺失时无法封存。

    乙厂自己的铸件仍只落在它保留的 A、C 炉格上，因此本厂外键依然成立，
    唯一失败是甲厂铸件 102 的跨厂引用找不到 (beta,B,1)。
    """
    with image_connection() as stub:
        stub.executescript(_FURNACE_DDL)
        stub.executemany("INSERT INTO furnace(mill,cell,slot,label) VALUES (?,?,?,?)", [
            ("beta", "A", 1, "乙厂 A 格 1 位"),
            ("beta", "C", 1, "乙厂 C 格 1 位（缺 B 存根）"),
        ])
        stub.executemany(
            "INSERT INTO cast_piece(piece_id,mill,cell,slot,ref_mill,mark) VALUES (?,?,?,?,?,?)", [
                (201, "beta", "A", 1, "beta", "local"),
                (202, "beta", "A", 1, "alpha", "cross"),
                (203, "beta", "C", 1, "beta", "local"),
            ])
        return stub.serialize()
