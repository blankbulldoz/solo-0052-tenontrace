"""新旧主键对照与行级分类（改键 / 新插入 / 老删除）。"""
from .errors import DomainError
from .reverse import reverse_cast, revive_cell
from .rows import read_rows


def _index(rows, positions):
    result = {}
    for row in rows:
        key = tuple(row[i] for i in positions)
        if key in result:
            raise DomainError("revival_duplicate_key", "镜像中出现重复主键，无法建立对照。")
        result[key] = row
    return result


def translate_new_key(new_key, crosswalk):
    """按前向键对照把新形状主键翻译回旧形状主键。"""
    old_key = []
    for value, pair in zip(new_key, crosswalk):
        translated, state = reverse_cast(value, pair["cast"])
        if state != "recovered":
            return None
        old_key.append(translated)
    return tuple(old_key)


def build_key_bridge(old_db, new_db, target, old_table, crosswalk, parent_bridges=None):
    """建立新键 -> 旧键的实证桥接表。

    键列改名后无法靠位置恒等翻译，因此优先用两类证据锁定同一实体：
    1. 父表桥接：若该表键含引用改名父键的外键，先翻译外键再配合其余键列；
    2. 属性指纹：把非键投影列逆投影后与留档行比对打分，要求唯一最高分。
    找不到唯一匹配的新行不进桥接表，留给插入/缺证逻辑处理。
    """
    parent_bridges = parent_bridges or {}
    new_columns = [f["name"] for f in target["columns"]]
    old_columns = [c["name"] for c in old_table["columns"]]
    new_key_pos = [new_columns.index(k) for k in target["key"]]
    old_key_pos = [old_columns.index(k) for k in old_table["primary_key"]]
    new_rows = list(read_rows(new_db, target["name"], new_columns, target["key"]))
    old_rows = list(read_rows(old_db, old_table["name"], old_columns, old_table["primary_key"]))
    reverse_map = {field["from"]["column"]: field["name"]
                   for field in target["columns"] if "column" in field["from"]}

    rules = []
    for field in target["columns"]:
        if field["name"] in target["key"] or "column" not in field["from"]:
            continue
        if field["from"]["column"] in old_columns and field["name"] in new_columns:
            rules.append((field["name"], field["from"]))
    bridge = {}
    for row in new_rows:
        new_row = dict(zip(new_columns, row))
        new_key = tuple(row[i] for i in new_key_pos)
        seeded = _fk_seed(new_row, old_table, old_rows, old_columns,
                          old_key_pos, parent_bridges, reverse_map)
        if seeded is not None:
            bridge[new_key] = seeded
            continue
        scored = []
        for old in old_rows:
            old_row = dict(zip(old_columns, old))
            agree = 0
            for new_name, rule in rules:
                cell = revive_cell(rule, new_row, new_name)
                if cell["state"] == "missing" or cell["value"] is None:
                    continue
                if old_row[rule["column"]] == cell["value"]:
                    agree += 1
            scored.append((agree, old))
        positive = [item for item in scored if item[0] > 0]
        best = max((item[0] for item in positive), default=0)
        winners = [old for agree, old in positive if agree == best]
        if best >= 2 and len(winners) == 1:
            bridge[new_key] = tuple(winners[0][i] for i in old_key_pos)
    return bridge


def _fk_seed(new_row, old_table, old_rows, old_columns, old_key_pos, parent_bridges, reverse_map):
    """用父表键桥接翻译外键，再用其余键列在留档中定位唯一同一行。"""
    for fk in old_table["foreign_keys"]:
        parent_bridge = parent_bridges.get(fk["parent"])
        if not parent_bridge:
            continue
        new_locals = [reverse_map.get(col) for col in fk["columns"]]
        if any(name is None for name in new_locals):
            continue
        new_value = tuple(new_row[name] for name in new_locals)
        if any(value is None for value in new_value):
            continue
        old_parent = parent_bridge.get(new_value)
        if old_parent is None:
            continue
        # 外键部分用翻译后的旧父键，其余主键列（如 reading）按恒等值匹配。
        wanted = dict(zip(fk["columns"], old_parent))
        fk_columns = set(fk["columns"])
        for key_column in old_table["primary_key"]:
            if key_column in fk_columns:
                continue
            new_name = reverse_map.get(key_column)
            if new_name is not None:
                wanted[key_column] = new_row[new_name]
        matches = []
        for old in old_rows:
            old_row = dict(zip(old_columns, old))
            if all(old_row[col] == value for col, value in wanted.items()):
                matches.append(tuple(old[i] for i in old_key_pos))
        if len(matches) == 1:
            return matches[0]
    return None


def classify(old_db, new_db, table_spec, old_table, target, new_table, key_bridge=None):
    """返回 (matched, inserted, deleted) 三类行，均带键值与完整行。

    matched：新库中的行，其旧主键能通过键桥接（改键）或恒等逆推在留档中找到。
    inserted：新库中的行，在留档中找不到对应实体（新版继续写入产生）。
    deleted：留档旧库中存在、但新库已没有对应主键的行（前向投影之外的删除）。
    """
    key_bridge = key_bridge or {}
    old_columns = [c["name"] for c in old_table["columns"]]
    old_positions = [old_columns.index(k) for k in old_table["primary_key"]]
    available = {c["name"] for c in new_table["columns"]}
    new_available = [f["name"] for f in target["columns"] if f["name"] in available]
    new_positions = [new_available.index(k) for k in target["key"]]
    old_rows = list(read_rows(old_db, old_table["name"], old_columns, old_table["primary_key"]))
    new_rows = list(read_rows(new_db, target["name"], new_available, target["key"]))
    old_index = _index(old_rows, old_positions)

    matched, inserted, used = [], [], set()
    for row in new_rows:
        new_key = tuple(row[i] for i in new_positions)
        old_key = key_bridge.get(new_key)
        if old_key is None:
            translated = translate_new_key(new_key, table_spec["crosswalk"])
            if translated is not None and translated in old_index:
                old_key = translated
        if old_key is not None and old_key in old_index:
            used.add(old_key)
            matched.append({"new_key": new_key, "old_key": old_key,
                            "new_row": dict(zip(new_available, row)),
                            "old_row": dict(zip(old_columns, old_index[old_key]))})
        else:
            inserted.append({"new_key": new_key, "old_key": old_key,
                             "new_row": dict(zip(new_available, row))})
    deleted = [{"old_key": tuple(row[i] for i in old_positions),
                "old_row": dict(zip(old_columns, row))}
               for row in old_rows if tuple(row[i] for i in old_positions) not in used]
    return matched, inserted, deleted
