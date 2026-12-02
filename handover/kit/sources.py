"""确定性构造铸样交接件使用的三份冻结来源快照。

所有快照都通过榫谱自己的 ``tenontrace.engine.image_connection`` 在内存中建库，
再用 ``Connection.serialize()`` 导出字节 —— 与 ``tenontrace.sample_data.raw_example``
完全同一条输入路径（回滚日志格式文件头、页对齐、可被工作台登记）。

三份快照的分工：

- ``cast_handover``      主交接现场：炉位 / 铸样 / 化验三张关联表，含 ``001`` 与 ``1``
                         这对挂牌号，以及全部规范十进制重量文本（方案甲、乙共同的源）。
- ``id_crosswalk``       标识现场：只有挂牌号表，专门回放 ``001`` / ``1`` 在
                         ``keep`` 与 ``text_integer`` 主键投影下的机械结果。
- ``weight_writing``     重量写法边界现场：小数、千分位、空格、非数字、空值，
                         专门回放口径二（只能整数）对非规范文本的阻塞凭证。

这里的数据是为交接演练合成的“现场镜像”，数值与编号均为演练数据；
真实班组的源快照应由当班库导出后按同一流程登记。
"""
from __future__ import annotations

from tenontrace.engine import image_connection


def _serialize(script: str) -> bytes:
    with image_connection() as db:
        db.executescript(script)
        return db.serialize()


def field_snapshot_bytes() -> bytes:
    """主交接现场：3 个炉位 + 11 个铸样 + 5 条化验，共 19 行。

    ``cast_piece`` 的主键是文本挂牌号 ``piece_no``；其中 ``'001'``（三位补零
    标准挂牌）与 ``'1'``（夜班手写简写）两行的炉位、 epoch、重量、批次、涂层
    完全一致，只有编号和登记班组不同 —— 这正是需要业务裁定“是否同一铸样”的现场。
    """
    return _serialize(
        """
        PRAGMA foreign_keys=ON;
        CREATE TABLE furnace (
            cell TEXT, epoch INTEGER, note TEXT,
            PRIMARY KEY (cell, epoch)
        ) WITHOUT ROWID;

        CREATE TABLE cast_piece (
            piece_no   TEXT PRIMARY KEY,
            cell       TEXT,
            epoch      INTEGER,
            mass_text  TEXT,
            batch_ref  TEXT,
            coating    BLOB,
            shift      TEXT,
            FOREIGN KEY (cell, epoch) REFERENCES furnace(cell, epoch)
        );
        CREATE INDEX cast_piece_heat ON cast_piece(cell, epoch);

        CREATE TABLE assay (
            piece_no TEXT,
            reading  INTEGER,
            memo     TEXT,
            PRIMARY KEY (piece_no, reading),
            FOREIGN KEY (piece_no) REFERENCES cast_piece(piece_no)
        ) WITHOUT ROWID;

        INSERT INTO furnace VALUES
            ('r04', 3, '返烧'),
            ('r04', 4, NULL),
            ('s12', 4, '窄槽');

        INSERT INTO cast_piece VALUES
            ('001', 'r04', 3, '1250', 'slate', x'00F3', '甲班'),
            ('002', 'r04', 4, '1500', 'slate', NULL,    '甲班'),
            ('003', 's12', 4, '990',  'opal',  x'11',   '乙班'),
            ('004', NULL,  4, '100',  NULL,    NULL,    '乙班'),
            ('1',   'r04', 3, '1250', 'slate', x'00F3', '丙班补录'),
            ('005', 'r04', 3, '800',  'slate', NULL,    '甲班'),
            ('006', 's12', 4, '750',  'opal',  NULL,    '乙班'),
            ('007', 'r04', 4, '650',  'slate', NULL,    '丙班'),
            ('008', NULL,  4, '500',  NULL,    NULL,    '丁班'),
            ('009', 'r04', 4, '450',  'slate', NULL,    '丁班'),
            ('010', 'r04', 4, NULL,   'slate', NULL,    '丁班');

        INSERT INTO assay VALUES
            ('001', 1, '挂牌首称留痕'),
            ('001', 2, NULL),
            ('003', 1, '化验复测'),
            ('1',   1, '丙班按简写编号复测'),
            ('006', 1, '重量复核');
        """
    )


def id_crosswalk_bytes() -> bytes:
    """标识现场：``'001'`` 与 ``'1'`` 作为两行文本主键并存。"""
    return _serialize(
        """
        CREATE TABLE piece_tag (
            tag         TEXT PRIMARY KEY,
            tag_format  TEXT,
            recorded_by TEXT,
            note        TEXT
        ) WITHOUT ROWID;

        INSERT INTO piece_tag VALUES
            ('001', '三位补零挂牌', '甲班', '炉前标准挂牌'),
            ('1',   '手写简写',     '丙班', '夜班补录，未补零'),
            ('002', '三位补零挂牌', '甲班', '炉前标准挂牌');
        """
    )


def weight_edges_bytes() -> bytes:
    """重量写法边界现场：覆盖规范/小数/千分位/空白/非数字/空值六类文本。"""
    return _serialize(
        """
        CREATE TABLE weight_writing (
            tag         TEXT PRIMARY KEY,
            mass_text   TEXT,
            writing_kind TEXT,
            note        TEXT
        ) WITHOUT ROWID;

        INSERT INTO weight_writing VALUES
            ('W-DEC', '1250.0', 'decimal',            '旧秤显示一位小数'),
            ('W-SEP', '1,500', 'thousands_separator','带千分位逗号'),
            ('W-SPC', ' 990 ', 'padding',           '首尾带空格'),
            ('W-TXT', '待定',   'non_numeric',      '尚未称重'),
            ('W-OK',  '1250',   'canonical',         '规范十进制整数文本（对照行）'),
            ('W-NUL', NULL,     'null',             '重量为空');
        """
    )


# key -> (文件名, 登记标题, 构造函数, 用途说明)
SNAPSHOTS = {
    "cast_handover": (
        "cast_handover.sqlite",
        "铸样交接主现场快照（001与1）",
        field_snapshot_bytes,
        "方案甲/乙共同绑定的三张关联表现场",
    ),
    "id_crosswalk": (
        "id_crosswalk.sqlite",
        "铸样编号001与1标识现场",
        id_crosswalk_bytes,
        "001/1 展示与核对标识探针",
    ),
    "weight_edges": (
        "weight_writing_edges.sqlite",
        "旧重量文本写法边界现场",
        weight_edges_bytes,
        "整数口径对非规范重量文本的阻塞探针",
    ),
}
