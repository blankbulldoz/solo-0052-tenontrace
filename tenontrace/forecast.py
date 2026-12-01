"""演练前的盘上建库估算：分阶段临时盘峰值与能跑完的建库策略。

估算只读取冻结来源与计划，不写入候选。每一行的记录载荷按 SQLite 记录
格式逐字节计算；B 树页数按页尺寸、局部载荷与溢出页规则推导，页利用率
取小体量盘上实测校准值。逐行投影可得时给出实测分布口径；投影会失败时
退到按列最大宽度乘行数的可操作上界；连列宽都取不到时明确判定依据不足。

每条策略同时给出两个口径：
- expected：按来源实际分布推导，通常与实测相差几个百分点；
- bound：按每行取最宽值、索引键全部落在临时文件推导，是可解释的上界。

选择策略时先找“上界也在盘内”的策略（稳妥），没有再找“期望峰值留出余量”
的策略（可行但带风险），两者都没有才判定跑不完。
"""

import math

from .bounds import IMAGE_BYTES
from .engine import image_connection
from .errors import DomainError
from .projection import projected
from .rows import read_rows

PAGE_SIZES = (4096, 512)
TEMP_MODES = ("memory", "file")
JOURNAL_MODES = ("delete", "wal")
INDEX_ORDERS = ("last", "first")
FILL = 0.84                 # 实测量：顺序插入后数据页单元占用 / 可用字节
FIRST_INDEX_GROWTH = 1.02   # 索引先建时插入导致更多页分裂
SAFETY = 1.10               # 期望峰值的建议余量
WAL_FRAME = 24
SORT_OVERHEAD = 64 * 1024
DEFAULT_CACHE = 2 * 1024 * 1024
MAX_BUDGET = 1 << 44


# --- SQLite 记录格式 -------------------------------------------------------


def varint_len(number):
    number = max(int(number), 0)
    for width, limit in enumerate((0x7F, 0x3FFF, 0x1FFFFF, 0x0FFFFFFF, 0x7FFFFFFFF,
                                   0x3FFFFFFFFFF, 0x1FFFFFFFFFFFF, 0xFFFFFFFFFFFFFF), start=1):
        if number <= limit:
            return width
    return 9


def value_size(value):
    if value is None:
        return 0
    kind = type(value)
    if kind is int:
        if value in (0, 1):
            return 0
        if -128 <= value <= 127:
            return 1
        if -32768 <= value <= 32767:
            return 2
        if -8388608 <= value <= 8388607:
            return 3
        if -(1 << 31) <= value < (1 << 31):
            return 4
        if -(1 << 47) <= value < (1 << 47):
            return 6
        return 8
    if kind is float:
        return 8
    if kind is str:
        return len(value.encode("utf-8"))
    if kind is bytes:
        return len(value)
    raise TypeError(value)


def serial_width(kind, size):
    if kind in ("INTEGER", "REAL"):
        return 1
    if kind == "BLOB":
        return varint_len(12 + 2 * size)
    return varint_len(13 + 2 * size)


def payload_size(values):
    """一行记录在页内的载荷字节数（含记录头）。"""
    serial = 0
    body = 0
    for value in values:
        size = value_size(value)
        if isinstance(value, str):
            serial += varint_len(13 + 2 * size)
        elif isinstance(value, bytes):
            serial += varint_len(12 + 2 * size)
        else:
            serial += 1
        body += size
    return varint_len(1 + serial) + serial + body


def max_payload_size(fields):
    """fields 为 (kind, 最大字节数)；给出最宽记录的载荷字节数。"""
    serial = sum(serial_width(kind, size) for kind, size in fields)
    return varint_len(1 + serial) + serial + sum(size for _, size in fields)


def local_payload(payload, page):
    """SQLite 页内局部载荷与溢出页数（WITHOUT ROWID 表与索引的 B 树单元）。"""
    max_local = ((page - 12) * 64) // 255 - 23
    min_local = ((page - 12) * 32) // 255 - 23
    if payload <= max_local:
        return payload, 0
    local = min_local + (payload - min_local) % (page - 4)
    if local > max_local:
        local = min_local
    return local, math.ceil((payload - local) / (page - 4))


def cell_bytes(payload, page):
    local, overflow = local_payload(payload, page)
    size = varint_len(payload) + local + 2 + (4 if overflow else 0)
    return size, overflow


def btree(payloads, page, *, count=None):
    """一个 B 树的数据页 + 溢出页总数。"""
    if count is None:
        total = 0
        overflow = 0
        rows = 0
        for payload in payloads:
            size, extra = cell_bytes(payload, page)
            total += size
            overflow += extra
            rows += 1
    else:
        size, extra = cell_bytes(payloads, page)
        total = size * count
        overflow = extra * count
        rows = count
    if not rows:
        return 1
    return math.ceil(total / ((page - 8) * FILL)) + overflow


def schema_pages(objects):
    return 1 + (max(objects, 1) - 1) // 40


# --- 来源事实 -------------------------------------------------------------


def _origins(plan, cartridge):
    return {table["name"]: table for table in cartridge["catalog"]["tables"]}


def _normalized(field):
    rule = field["from"]
    if "column" in rule and "cast" not in rule:
        return {**field, "from": {**rule, "cast": "keep"}}
    return field


def projected_rows(source, plan, origins):
    """逐行投影，给出每行 (表载荷, 键载荷, [索引载荷])；失败时返回说明。"""
    observed = []
    for table in plan["targets"]:
        origin = origins.get(table["source"])
        if origin is None:
            return None, {"code": "source_table", "table": table["source"]}
        columns = [column["name"] for column in origin["columns"]]
        names = [field["name"] for field in table["columns"]]
        position = {value: index for index, value in enumerate(names)}
        fields = {field["name"]: _normalized(field) for field in table["columns"]}
        rows = []
        try:
            for row in read_rows(source, table["source"], columns, origin["primary_key"]):
                values = dict(zip(columns, row))
                product = [projected(fields[name], values, key=name in table["key"]) for name in names]
                keys = [product[position[name]] for name in table["key"]]
                entries = []
                for index in table.get("indexes", []):
                    order = list(index["columns"]) + [name for name in table["key"]
                                                      if name not in index["columns"]]
                    entries.append(payload_size([product[position[name]] for name in order]))
                rows.append((payload_size(product), payload_size(keys), entries))
        except DomainError as exc:
            return None, {"code": exc.code, "table": table["name"], **exc.details}
        observed.append({"name": table["name"], "rows": rows,
                         "indexes": [index["name"] for index in table.get("indexes", [])]})
    return observed, None


def column_maxima(source, plan, origins):
    """按列最大字节数推导上界，每张源表只扫一次。"""
    maxima = []
    caches = {}
    for table in plan["targets"]:
        origin = origins[table["source"]]
        if table["source"] not in caches:
            columns = [column["name"] for column in origin["columns"]]
            expression = ", ".join(f'coalesce(max(length(cast("{name}" AS BLOB))), 0)' for name in columns)
            values = source.execute(f'SELECT {expression} FROM "{table["source"]}"').fetchone()
            caches[table["source"]] = dict(zip(columns, (int(value) for value in values)))
        widths = caches[table["source"]]
        fields = []
        for field in table["columns"]:
            rule = field["from"]
            if "literal" in rule:
                literal = rule["literal"]
                size = 0 if literal is None else len(str(literal).encode("utf-8"))
                fields.append((field["kind"], size))
            elif rule.get("cast", "keep") == "text_integer":
                fields.append((field["kind"], 20))
            elif rule.get("cast", "keep") == "integer_real":
                fields.append(("REAL", 8))
            elif rule.get("cast", "keep") == "integer_text":
                fields.append((field["kind"], 20))
            else:
                fields.append((field["kind"], widths[rule["column"]]))
        names = [field["name"] for field in table["columns"]]
        position = {value: index for index, value in enumerate(names)}
        entries = []
        for index in table.get("indexes", []):
            order = list(index["columns"]) + [name for name in table["key"]
                                              if name not in index["columns"]]
            fields_of_index = [fields[position[name]] for name in order]
            entries.append({"name": index["name"], "payload": max_payload_size(fields_of_index)})
        maxima.append({"name": table["name"], "rows": origin["row_count"],
                       "payload": max_payload_size(fields), "indexes": entries})
    return maxima


# --- 候选体积 -------------------------------------------------------------


def _candidate(observed, maxima, page):
    """按页尺寸给出两个口径的候选体积明细。

    明细保留每张表的字节数和每个索引的字节数、键总量，便于按建库顺序推导
    “某一时刻候选库里已经有什么”。
    """
    expected = {"schema": 0, "tables": 0, "indexes": [], "bytes": 0}
    upper = {"schema": 0, "tables": 0, "indexes": [], "bytes": 0}
    objects = 0
    for entry in observed or []:
        expected["tables"] += btree([row[0] for row in entry["rows"]], page) * page
        objects += 1
        for offset in range(len(entry["indexes"])):
            entries = [row[2][offset] for row in entry["rows"]]
            expected["indexes"].append({"bytes": btree(entries, page) * page, "keys": sum(entries)})
            objects += 1
    for entry in maxima:
        upper["tables"] += btree(entry["payload"], page, count=entry["rows"]) * page
        objects += 1
        for index in entry["indexes"]:
            upper["indexes"].append({
                "bytes": btree(index["payload"], page, count=entry["rows"]) * page,
                "keys": index["payload"] * entry["rows"]})
            objects += 1
    shared = schema_pages(objects) * page
    expected["schema"] = upper["schema"] = shared
    expected["bytes"] = shared + expected["tables"] + sum(i["bytes"] for i in expected["indexes"])
    upper["bytes"] = shared + upper["tables"] + sum(i["bytes"] for i in upper["indexes"])
    return expected, upper


# --- 策略 -----------------------------------------------------------------


def _journal(candidate, page, mode):
    """DELETE 只回滚事务开始时已存在的页；WAL 帧在检查点前累积全部写入页。

    候选库在空库上新建，事务开始时只有 schema 页，因此 DELETE 日志始终很小；
    WAL 不为本事务新建的页单独留帧，但会在检查点前保留全部写入页。
    """
    if mode == "wal":
        size = 32 + WAL_FRAME * (math.ceil(candidate / page) + 1) + candidate
        return size, size
    return max(512, page), max(512, page * 4)


def _sorter(keys, cache):
    """逐个索引建索引；单个索引的键总量超过排序缓存时，整份排序落到临时文件。

    实测：键量 ≤ cache 时无临时文件；一旦超过，落盘的就是整份键集，
    而不是超出部分。
    """
    largest = max(keys, default=0)
    return largest if largest > cache else 0


def _timeline(bucket, page, temp_store, index_order, cache, growth):
    """按建库顺序推出候选库与排序临时文件的“同一时刻”组合。

    返回 (最终候选字节, 期望峰值时刻的总占用, 单个索引的排序临时文件字节)。

    索引后建时，第 j 个索引的排序文件与“表 + 前 j-1 个索引”同时存在；随着
    排序结果写入 B 树，排序文件逐步缩小、索引页逐步增长，两者此消彼长。
    实测表明这一时刻的占用通常不超过最终候选体积，所以期望峰值取
    max(最终候选, 表与先前索引 + 排序文件)。索引先建时没有排序临时文件。
    """
    candidate = int(bucket["bytes"] * growth)
    if index_order == "first" or temp_store == "memory":
        return candidate, candidate, 0
    built = bucket["tables"] + bucket["schema"]
    peak = candidate
    sort_peak = 0
    for index in bucket["indexes"]:
        spill = index["keys"] if index["keys"] > cache else 0
        peak = max(peak, built + spill)
        sort_peak = max(sort_peak, spill)
        built += index["bytes"]
    return candidate, peak, sort_peak


def _strategy(name, basis, page, temp_store, journal_mode, index_order,
              bucket, upper, source_bytes, cache):
    """一条具体建库策略的分阶段峰值。

    峰值是同一时刻的占用，不是各阶段最大值的和：

    - DELETE 日志只回滚事务开始时已有的页，候选库为空库，故始终很小；
    - WAL 帧在检查点前累积，与峰值时刻的候选库叠加；
    - 索引后建的排序临时文件与当时已落盘的候选页重叠，按时间顺序取最大；
    - 索引先建时没有排序临时文件，但插入要维护索引，候选多 2% 页分裂。

    期望值按实测分布推导；上界按“最终候选取最宽行、排序文件取整份键集”叠加，
    是保守但可解释的上界。
    """
    if basis == "upper":
        bucket = upper
    growth = FIRST_INDEX_GROWTH if index_order == "first" else 1.0
    candidate, peak, sort_peak = _timeline(bucket, page, temp_store, index_order, cache, growth)
    candidate_upper = int(upper["bytes"] * growth)
    sort_upper = 0 if index_order == "first" or temp_store == "memory" else (
        max((index["keys"] for index in upper["indexes"]), default=0) + SORT_OVERHEAD
        if max((index["keys"] for index in upper["indexes"]), default=0) > cache else 0)
    journal, journal_bound = _journal(peak, page, journal_mode)
    # 上界：最终候选 + 整份排序文件（即便二者不会同时达到最大）再叠加日志上界。
    peak_upper = candidate_upper + sort_upper
    _, journal_upper = _journal(peak_upper, page, journal_mode)
    expected_peak = source_bytes + peak + journal
    bound_peak = source_bytes + peak_upper + journal_upper
    return {
        "name": name, "basis": basis, "page_size": page,
        "temp_store": temp_store, "journal_mode": journal_mode, "index_order": index_order,
        "source_copy": source_bytes,
        "candidate": candidate, "candidate_upper": candidate_upper,
        "index_build": sort_peak, "index_build_bound": sort_upper,
        "journal": journal, "journal_bound": journal_bound,
        "peak_candidate": peak, "expected_peak": expected_peak, "peak": bound_peak,
        "ram_index": sort_upper if temp_store == "memory" else 0,
        "candidate_pages": max(1, math.ceil(candidate / page)),
    }


def _label(item):
    page = "页 4096 B" if item["page_size"] == 4096 else "页 512 B"
    temp = "排序驻内存" if item["temp_store"] == "memory" else "排序落临时文件"
    journal = "DELETE 日志" if item["journal_mode"] == "delete" else "WAL 日志"
    order = "索引后建" if item["index_order"] == "last" else "索引先建"
    basis = "实测分布" if item["basis"] == "expected" else "最宽行上界"
    return f"{basis} · {page} · {temp} · {journal} · {order}"


def _listing(observed, maxima, source_bytes, cache):
    items = []
    for page in PAGE_SIZES:
        expected, upper = _candidate(observed or [], maxima, page)
        bases = [("upper", upper)]
        if observed:
            bases.insert(0, ("expected", expected))
        for basis, bucket in bases:
            for temp_store in TEMP_MODES:
                for journal_mode in JOURNAL_MODES:
                    for index_order in INDEX_ORDERS:
                        name = f"p{page}:{basis}:{temp_store}:{journal_mode}:{index_order}"
                        item = _strategy(name, basis, page, temp_store, journal_mode,
                                         index_order, bucket, upper, source_bytes, cache)
                        item["label"] = _label(item)
                        items.append(item)
    return items


def recommend(items, budget):
    """预算内选策略：先稳妥（上界也放得下），再可行（期望峰值留余量）。

    返回 (选中项或 None, 判定, 候选清单)。判定为 safe、likely 或 none。
    """
    ranked = sorted(items, key=lambda item: (item["peak"], item["expected_peak"], item["ram_index"]))
    if budget is None:
        return None, "unbudgeted", ranked
    for item in ranked:
        if item["peak"] <= budget:
            return item, "safe", ranked
    for item in ranked:
        if item["expected_peak"] * SAFETY <= budget:
            return item, "likely", ranked
    return None, "none", ranked


def stages(item):
    return {
        "source_copy": {"bytes": item["source_copy"],
                        "note": "来源快照在临时盘的独立副本；来源只读挂载时为 0。"},
        "candidate": {"bytes": item["candidate"], "bound": item["candidate_upper"],
                      "note": "候选库字节：目标表、索引与 schema。"},
        "index_build": {"bytes": item["index_build"], "bound": item["index_build_bound"],
                        "note": "CREATE INDEX 排序临时文件；索引先建或排序驻内存时为 0。"},
        "journal": {"bytes": item["journal"], "bound": item["journal_bound"],
                    "mode": item["journal_mode"],
                    "note": "DELETE 只回滚既有页；WAL 帧在检查点前累积全部写入页。"},
    }


# --- 入口 -----------------------------------------------------------------


def _insufficient(reason, *, source_bytes, budget):
    return {
        "status": "insufficient", "source": None, "source_bytes": source_bytes,
        "evidence": {"level": "insufficient", "complete": False, "rows": 0,
                     "note": "无法在预算内取得来源分布，不能给出可信的临时盘峰值。",
                     "blocked": None, "reasons": [reason]},
        "stages": {}, "strategies": [], "chosen": None, "chosen_strategy": None,
        "verdict": "none", "minimum": None, "budget": budget,
        "fits": False if budget is not None else None,
        "recommendation": "先登记可读来源并冻结计划；若来源本身不可读，应在接入阶段修复后重试。",
        "candidate_limit": IMAGE_BYTES,
    }


def estimate(source_data, plan, cartridge, *, budget=None, cache=DEFAULT_CACHE):
    source_bytes = len(source_data)
    origins = _origins(plan, cartridge)
    missing = sorted({table["source"] for table in plan["targets"] if table["source"] not in origins})
    if missing:
        return _insufficient(f"来源目录缺少表 {', '.join(missing)}。", source_bytes=source_bytes, budget=budget)
    try:
        with image_connection(source_data) as source:
            observed, blocked = projected_rows(source, plan, origins)
            maxima = column_maxima(source, plan, origins)
    except DomainError as exc:
        return _insufficient(f"来源无法在指令预算内读取（{exc.code}）。", source_bytes=source_bytes, budget=budget)
    if observed is None:
        evidence = {"level": "column_maxima", "complete": False,
                    "rows": sum(entry["rows"] for entry in maxima),
                    "note": "逐行投影当前会失败，按列最大宽度乘行数给出可操作上界；"
                            "上界不保证该计划能通过演练，但可用来判断盘是否够。",
                    "blocked": blocked, "reasons": []}
        status = "bounded"
    else:
        evidence = {"level": "rows", "complete": True,
                    "rows": sum(len(entry["rows"]) for entry in observed),
                    "note": "已逐行投影全部来源行，同时给出每行取最宽值的上界。",
                    "blocked": None, "reasons": []}
        status = "estimated"
    items = _listing(observed, maxima, source_bytes, cache)
    chosen, verdict, ranked = recommend(items, budget)
    reference = chosen or ranked[0]
    cheapest = min(items, key=lambda item: (item["expected_peak"], item["peak"], item["ram_index"]))
    for item in items:
        item["fits"] = None if budget is None else item["peak"] <= budget
        item["likely"] = None if budget is None else item["expected_peak"] * SAFETY <= budget
    return {
        "status": status, "source": plan["source"], "source_bytes": source_bytes,
        "evidence": evidence, "page_sizes": list(PAGE_SIZES),
        "candidate_limit": IMAGE_BYTES, "cache_size": cache,
        "stages": stages(reference),
        "strategies": sorted(items, key=lambda item: (item["peak"], item["expected_peak"], item["ram_index"])),
        "chosen": None if chosen is None else chosen["name"],
        "chosen_strategy": chosen, "verdict": verdict,
        "minimum": cheapest, "bound_minimum": ranked[0], "reference": reference,
        "budget": budget,
        "fits": None if budget is None else verdict != "none",
        "recommendation": _recommendation(chosen, cheapest, ranked[0], budget, evidence, verdict),
    }


def _recommendation(chosen, cheapest, smallest, budget, evidence, verdict):
    if evidence["level"] != "rows":
        # 分布不可得，所有数字都是上界；不宣称“期望值”。
        head = "按最宽行推导，全部数字都是上界。"
        if budget is None:
            return f"{head}最低上界 {smallest['peak']} 字节（{smallest['label']}）。"
        if chosen is None:
            return (f"{head}给定 {budget} 字节盘内没有能跑完的策略；最低上界 {smallest['peak']} 字节。"
                    "请扩大临时盘，或减少/推迟目标索引。")
        return (f"{head}给定 {budget} 字节盘，选择「{chosen['label']}」：上界 {chosen['peak']} 字节。"
                "上界在盘内，可据此放行；计划本身能否通过演练另行判定。")
    suffix = ""
    if budget is None:
        return (f"最低期望峰值 {cheapest['expected_peak']} 字节（{cheapest['label']}），"
                f"对应上界 {cheapest['peak']} 字节。{suffix}")
    if chosen is None:
        return (f"给定 {budget} 字节盘内没有能跑完的策略；最低期望峰值 {cheapest['expected_peak']} 字节，"
                f"最低可解释上界 {smallest['peak']} 字节。请扩大临时盘，或减少/推迟目标索引。")
    risk = "上界也在盘内。" if verdict == "safe" else "仅有期望峰值留出余量，仍可能触及上界。"
    return (f"给定 {budget} 字节盘，选择「{chosen['label']}」："
            f"期望峰值 {chosen['expected_peak']} 字节、上界 {chosen['peak']} 字节。{risk}{suffix}")


# --- 演练前检查 -----------------------------------------------------------


def budget_of(payload):
    from .shapes import object_fields
    object_fields(payload, (), ("disk_bytes",))
    budget = payload.get("disk_bytes")
    if budget is not None and (type(budget) is not int or not 0 < budget <= MAX_BUDGET):
        raise DomainError("disk_budget", "盘预算须为 1 字节到 16 TiB 之间的整数。")
    return budget


def check(store, blueprint, payload):
    budget = budget_of(payload)
    entry = store.blueprint(blueprint)
    plan = entry["plan"]
    cartridge = store.cartridge(plan["source"])
    return estimate(store.image(plan["source"]), plan, cartridge, budget=budget)


def block(report, budget):
    """把估算结果转成演练阻塞原因；无预算或可跑完时返回 None。"""
    if not report["evidence"]["complete"] and report["evidence"]["level"] != "column_maxima":
        return {"code": "capacity_evidence", "message": "来源分布依据不足，无法确认临时盘峰值。",
                "details": {"level": report["evidence"]["level"], "reasons": report["evidence"]["reasons"]}}
    if budget is not None and report["fits"] is False:
        minimum = report["minimum"]
        return {"code": "capacity", "message": "给定临时盘内没有能完成建库的策略。",
                "details": {"budget": budget, "required_bound": minimum["peak"],
                            "required_expected": minimum["expected_peak"],
                            "strategy": minimum["label"]}}
    return None
