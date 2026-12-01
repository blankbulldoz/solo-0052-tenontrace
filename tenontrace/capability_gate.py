"""把演练阶段失败分成「样本/计划不满足」与「运行时能力不足」两类。

基线把一切 DomainError 都记成阻塞凭证，凭证只带阶段和错误码。矩阵需要知道
失败究竟属于哪一边，因此这里在错误码之外再看两条运行时事实：

* 该 SQLite 是否具备计划显式声明的能力（``check`` / ``expression`` / ``generated``
  用到的函数）；
* 失败语句是否正是「本引擎不认识这个函数/语法」。

``required`` 是对计划的静态扫描：它只读冻结计划，不接触来源或候选，因此对
同一份计划在任何运行时上给出的能力需求清单都相同，可以并排比较。
"""
import re

# SQL 中可能出现在 check / expression / generated 里的函数名；只有这些名字才会
# 被静态能力扫描识别，其它函数仍由 SQLite 在执行时判定。
_FUNCTIONS = ("unistr", "unistr_quote", "octet_length", "concat", "concat_ws",
              "format", "printf", "json_valid", "json_extract", "round", "length",
              "instr", "substr", "trim", "upper", "lower", "abs", "iif", "if")
_CALL = re.compile(r"\b([a-z_][a-z0-9_]*)\s*\(")

# 这些函数影响数据语义（而非「能否建成」）；同一份计划在不同版本上可能得到
# 不同内容指纹。其余已知函数只有在当前引擎缺它时才会让建表失败，由 SQLite
# 直接报错，不需要静态白名单。
SEMANTIC_CAPABILITIES = {"round"}
# 函数名 → capabilities.CAPABILITIES 里的探测名。未列出的函数按同名探测。
PROBE_ALIASES = {"round": "round_half_even"}


def uses(sql):
    return sorted({name for name in _CALL.findall((sql or "").lower()) if name in _FUNCTIONS})


def probe_names(functions):
    return sorted({PROBE_ALIASES.get(name, name) for name in functions})


def required(plan):
    """静态列出计划显式要求的函数能力，按目标表分组。"""
    tables = []
    for table in plan["targets"]:
        build = set()
        semantic = set()
        for column in table["columns"]:
            for function in uses(column.get("check")) + uses(column["from"].get("generated")):
                (semantic if function in SEMANTIC_CAPABILITIES else build).add(function)
        for index in table["indexes"]:
            for function in uses(index.get("expression")):
                (semantic if function in SEMANTIC_CAPABILITIES else build).add(function)
        if build or semantic:
            tables.append({"table": table["name"], "build": sorted(build), "semantic": sorted(semantic)})
    build_all = sorted({name for entry in tables for name in entry["build"]})
    semantic_all = sorted({name for entry in tables for name in entry["semantic"]})
    return {"tables": tables, "build": build_all, "semantic": semantic_all}


def missing(plan, runtime):
    """比较计划声明的能力与本运行时实际探测到的能力。"""
    needs = required(plan)
    absent = [name for name in probe_names(needs["build"]) if not runtime.has(name)]
    semantic = [name for name in probe_names(needs["semantic"]) if not runtime.has(name)]
    return {"required": needs, "absent": absent, "semantic_absent": semantic}
