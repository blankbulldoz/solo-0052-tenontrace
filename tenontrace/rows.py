import base64
import json

from .bounds import CURSOR_CHARS, SAMPLE_ROWS, VALUE_BYTES
from .errors import DomainError, require
from .names import quote
from .wire import scalar

# SQLite 对主键的 ORDER BY 本身不是稳定的翻页依据：无 BLOB 亲和性的列会把
# 数值与文本按数值转换比较，同一列里的 "7" 与 7 可能相等；列的亲和性还会决定
# 存储类次序。这里显式定义全序：先按存储类（空值 < 数值 < 文本 < 二进制），
# 再在该类内沿用 SQLite 序（文本 BINARY、数值按数值、二进制按字节），最后用
# typeof 断开 integer 与 real 的完全相等。每行在该总序中位置唯一；游标保存
# 最后一行主键的原始值与存储类，下一页严格取总序大于游标的前缀。
ORDER_RULE = ("按主键逐列：先空值、再数值、文本（BINARY）、二进制；"
              "同一存储类内按 SQLite 原序，同值再以 typeof 区分整数与实数。")


def storage_clause(column):
    name = quote(column)
    return (f"CASE typeof({name}) WHEN 'null' THEN 0 WHEN 'integer' THEN 1 WHEN 'real' THEN 1 "
            f"WHEN 'text' THEN 2 WHEN 'blob' THEN 3 ELSE 4 END")


def value_clause(column):
    """无亲和性的列引用：函数结果不带列的存储类亲和性，游标参数按自身存储类比较，
    不会因为主键列声明 TEXT 或 NUMERIC 而被悄悄转换。排序与游标判断都用它。"""
    name = quote(column)
    return f"ifnull({name},{name})"


def ordering(primary_key, *, reverse=False):
    tail = " DESC" if reverse else ""
    terms = []
    for key in primary_key:
        terms.extend((storage_clause(key) + tail,
                      f"{value_clause(key)} COLLATE BINARY{tail}",
                      f"typeof({quote(key)}){tail}"))
    return ",".join(terms)


def order_terms(value):
    """主键值在总序中的分量，与 ordering() 的表达式逐项对应。"""
    if type(value) is int:
        return (1, value, "integer")
    if type(value) is float:
        return (1, value, "real")
    if type(value) is str:
        return (2, value, "text")
    return (3, value, "blob")


def read_rows(db, table, columns, primary_key, *, limit=None):
    selected = ",".join(map(quote, columns))
    tail = "" if limit is None else " LIMIT ?"
    args = () if limit is None else (limit,)
    return db.execute(f"SELECT {selected} FROM {quote(table)} ORDER BY {ordering(primary_key)}{tail}", args)


def read_batch(db, table, columns, primary_key, *, after, limit):
    """按全序读取严格位于 after 之后的一批行；after 为主键值元组或 None。"""
    selected = ",".join(map(quote, columns))
    keys = ordering(primary_key)
    where, args = "", ()
    if after is not None:
        params = []
        for value in after:
            params.extend(order_terms(value))
        where = f" WHERE ({keys}) > ({','.join('?' * len(params))})"
        args = tuple(params)
    return db.execute(f"SELECT {selected} FROM {quote(table)}{where} ORDER BY {keys} LIMIT ?",
                      args + (limit,))


def read_before(db, table, primary_key, *, after, limit):
    """按全序倒读游标之前的一批行（只取主键列），用来定位上一页。"""
    selected = ",".join(map(quote, primary_key))
    params = []
    for value in after:
        params.extend(order_terms(value))
    predicate = f"({ordering(primary_key)}) < ({','.join('?' * len(params))})"
    return db.execute(f"SELECT {selected} FROM {quote(table['name'])} WHERE {predicate} "
                      f"ORDER BY {ordering(primary_key, reverse=True)} LIMIT ?",
                      tuple(params) + (limit,)).fetchall()


def prefix_count(db, table, primary_key, after):
    """游标之前（含游标行）的行数，用来给出「第 a–b 行 / 共 n 行」提示。"""
    params = []
    for value in after:
        params.extend(order_terms(value))
    keys = ordering(primary_key)
    return db.execute(f"SELECT count(*) FROM {quote(table['name'])} WHERE ({keys}) <= "
                      f"({','.join('?' * len(params))})", tuple(params)).fetchone()[0]


def cursor_token(value):
    """游标里的一个主键值：保留存储类，实数用可往返的十六进制写法。"""
    if type(value) is int:
        return ["integer", str(value)]
    if type(value) is float:
        return ["real", value.hex()]
    if type(value) is str:
        require(len(value.encode()) <= VALUE_BYTES, "cursor_value", "游标中的文本超出大小上限。")
        return ["text", value]
    if type(value) is bytes:
        require(len(value) <= VALUE_BYTES, "cursor_value", "游标中的二进制超出大小上限。")
        return ["blob", value.hex()]
    raise DomainError("cursor_value", "来源主键含空值，无法定位下一页。")


def from_cursor(value):
    require(isinstance(value, list) and len(value) == 2 and isinstance(value[1], str),
            "cursor_shape", "游标中的主键值格式无效。")
    kind, raw = value
    if kind == "integer":
        digits = raw[1:] if raw.startswith("-") else raw
        require(digits.isascii() and digits.isdigit() and (digits == "0" or digits[0] != "0"),
                "cursor_shape", "游标中的整数不是规范写法。")
        return int(raw)
    if kind == "real":
        try:
            number = float.fromhex(raw)
        except ValueError:
            raise DomainError("cursor_shape", "游标中的实数格式无效。") from None
        require(number.hex() == raw, "cursor_shape", "游标中的实数不是规范写法。")
        return number
    if kind == "text":
        require(len(raw.encode()) <= VALUE_BYTES, "cursor_value", "游标中的文本超出大小上限。")
        return raw
    if kind == "blob":
        try:
            data = bytes.fromhex(raw)
        except ValueError:
            raise DomainError("cursor_shape", "游标中的二进制格式无效。") from None
        require(data.hex() == raw and len(data) <= VALUE_BYTES, "cursor_shape", "游标中的二进制不是规范写法。")
        return data
    raise DomainError("cursor_shape", "游标中的值类型不受支持。")


def cursor_key(table, keys):
    require(isinstance(keys, list) and len(keys) == len(table["primary_key"]), "cursor_shape",
            "游标的键列数与来源主键不一致。", table=table["name"], primary_key=table["primary_key"])
    return tuple(from_cursor(value) for value in keys)


def encode_cursor(table, identity, key_values):
    payload = {"source": identity, "table": table["name"], "key": [cursor_token(v) for v in key_values]}
    text = _pack(payload)
    require(len(text) <= CURSOR_CHARS, "cursor_size",
            "该行主键过长，无法写入可分享的游标；请改用较短的键值定位。")
    return text


def decode_cursor(text, table, identity):
    require(isinstance(text, str) and 0 < len(text) <= CURSOR_CHARS, "cursor_shape", "游标长度超出允许范围。")
    try:
        payload = _unpack(text)
    except (ValueError, UnicodeError):
        raise DomainError("cursor_shape", "游标无法解析，请从第一页重新浏览。") from None
    require(isinstance(payload, dict) and set(payload) == {"source", "table", "key"}, "cursor_shape",
            "游标内容不完整。")
    if payload["source"] != identity or payload["table"] != table["name"]:
        raise DomainError("cursor_source",
                          "这个游标属于另一份来源或另一张表；请按原来源和原表重新定位。", status=409,
                          details={"cursor_source": payload.get("source"), "cursor_table": payload.get("table"),
                                   "source": identity, "table": table["name"]})
    return cursor_key(table, payload["key"])


def _pack(payload):
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unpack(text):
    padded = text + "=" * (-len(text) % 4)
    return json.loads(base64.urlsafe_b64decode(padded.encode()).decode())


def page(db, table, identity, *, size=SAMPLE_ROWS, cursor=None):
    """一页样本：全序游标定位，返回本页范围、剩余量、上一页与下一页游标。"""
    names = [column["name"] for column in table["columns"]]
    key_positions = [names.index(key) for key in table["primary_key"]]
    after = None if cursor is None else decode_cursor(cursor, table, identity)
    fetched = read_batch(db, table["name"], names, table["primary_key"], after=after, limit=size + 1).fetchall()
    notices = []

    def token(row):
        return encode_cursor(table, identity, [row[i] for i in key_positions])

    # 末行主键若长到放不进游标，就停在前一行并把游标记在它身上：这样下一页仍从
    # 原位置继续，不会因为无法生成游标而悄悄跳过这一行。
    shown = min(size, len(fetched))
    while shown and len(fetched) > shown:
        try:
            following = token(fetched[shown - 1])
            break
        except DomainError:
            shown -= 1
    else:
        following = None
    if shown == 0 and fetched:
        raise DomainError("cursor_size", "前几行的主键过长，无法生成翻页游标；请直接下载来源快照查看。")
    if shown < min(size, len(fetched)):
        notices.append("本页因主键过长提前结束，下一页从下一行继续。")
    rows = fetched[:shown]
    keys = [[scalar(row[i]) for i in key_positions] for row in rows]
    previous = None
    if after is not None:
        # 游标位于第 p 行之后，上一页从第 p+1-size 行开始。向前多取一行用于判断
        # 「上一页是否存在」：若前面不足 size 行，上一页就是第一页，previous 为空，
        # 但 has_previous 仍为真，界面据此回到第一页。
        earlier = read_before(db, table, table["primary_key"], after=after, limit=size)
        if len(earlier) == size:
            previous = encode_cursor(table, identity, earlier[-1])
    skipped = 0 if after is None else prefix_count(db, table, table["primary_key"], after)
    shown_to = skipped + len(rows)
    if table["row_count"] == 0:
        notices.append("这张表没有数据行。")
    elif not rows:
        notices.append("游标已经越过末页，没有更多行。")
    result = {
        "source": identity,
        "table": table["name"],
        "primary_key": table["primary_key"],
        "order": ORDER_RULE,
        "columns": names,
        "rows": [[scalar(value) for value in row] for row in rows],
        "keys": keys,
        "total": table["row_count"],
        "size": size,
        "start": skipped + 1 if rows else skipped,
        "end": shown_to,
        "remaining": table["row_count"] - shown_to,
        "has_more": following is not None,
        "has_previous": after is not None,
        "after": cursor,
        "next": following,
        "previous": previous,
        "notices": notices,
    }
    if rows:
        result["first_key"] = keys[0]
        result["last_key"] = keys[-1]
    return result


def check_primary_rows(db, table, keys):
    predicate = " OR ".join(f"{quote(key)} IS NULL" for key in keys)
    missing = db.execute(f"SELECT 1 FROM {quote(table)} WHERE {predicate} LIMIT 1").fetchone()
    require(missing is None, "source_null_key", "来源主键包含空值。", table=table)
