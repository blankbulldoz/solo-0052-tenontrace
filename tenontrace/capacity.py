"""两份小体量源库，以及在受限临时盘上的试建校准。

演练前估算的可信度必须实测。这里提供两份源库：

- ``blob``：BLOB 多而键少，单行约 6 KiB BLOB，目标只有一个二级索引；
- ``text``：源库体积相近，但目标复合索引更多、文本列更宽。

``calibrate`` 在受盘量约束的临时目录里真正建一次库：复用演练的建表、投影
与建索引代码，改为盘上落地；逐毫秒扫描目录，并从 ``/proc/<pid>/fd`` 读取
已删除的排序临时文件，得到实际峰值。盘量上限由“目录合计超过预算即截停”
模拟，因为 ``RLIMIT_FSIZE`` 只限制单个文件。

每个源库跑四个场景：宽裕盘、贴着上界的紧凑盘、缩小排序缓存以逼出索引构建
临时文件的小缓存盘，以及必然失败的不足盘。报告记录估算与实测的误差、
上界是否成立、排序临时文件的误差，以及“盘不够时确实失败”的证据。
"""

import json
import os
import signal
import sqlite3
import string
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import forecast
from .cartridges import inspect_image
from .wire import digest

ROOT = str(Path(__file__).resolve().parent.parent)
ACCURACY_LIMIT = 15.0   # 期望峰值与实测的允许偏差（含采样噪声）


def _pattern(index, width, salt=0):
    block = bytes(((index * 7 + salt + offset) % 251 for offset in range(64)))
    return (block * ((width // 64) + 1))[:width]


def _blob_source(rows=400, width=6000):
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "blob.sqlite")
        db = sqlite3.connect(path)
        db.execute("PRAGMA page_size=4096")
        db.execute("CREATE TABLE coating (id INTEGER PRIMARY KEY, batch TEXT NOT NULL, coat BLOB NOT NULL)")
        db.executemany("INSERT INTO coating VALUES (?,?,?)",
                       [(index, f"cb{index:06d}", _pattern(index, width)) for index in range(rows)])
        db.commit()
        data = Path(path).read_bytes()
        db.close()
    return data


def _text_source(rows=620, width=900):
    base = (string.ascii_lowercase * ((width // 26) + 1))[:width]
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "text.sqlite")
        db = sqlite3.connect(path)
        db.execute("PRAGMA page_size=4096")
        db.execute("CREATE TABLE label (id INTEGER PRIMARY KEY, batch TEXT NOT NULL, grade TEXT NOT NULL, "
                   "note TEXT, c1 TEXT, c2 TEXT, c3 TEXT)")
        db.executemany("INSERT INTO label VALUES (?,?,?,?,?,?,?)",
                       [(index, f"{base[:28]}{index:05d}", f"{base[:28]}{index:05d}", base,
                         f"{base}{index:05d}", f"{base}{index:05d}", f"{base}{index:05d}")
                        for index in range(rows)])
        db.commit()
        data = Path(path).read_bytes()
        db.close()
    return data


def _field(name, kind, column=None, **extra):
    return {"name": name, "kind": kind, "from": {"column": column or name, **extra}}


def _blob_plan(source):
    return {"source": source, "title": "涂层库盘上试建", "targets": [
        {"name": "coating_v2", "source": "coating", "key": ["id"], "columns": [
            _field("id", "INTEGER"), _field("batch", "TEXT"), _field("coat", "BLOB")],
         "indexes": [{"name": "coating_batch", "columns": ["batch"]}]}],
        "omit": []}


def _text_plan(source):
    return {"source": source, "title": "标签库盘上试建", "targets": [
        {"name": "label_v2", "source": "label", "key": ["id"], "columns": [
            _field("id", "INTEGER"), _field("batch", "TEXT"), _field("grade", "TEXT"),
            _field("note", "TEXT"), _field("c1", "TEXT"), _field("c2", "TEXT"), _field("c3", "TEXT")],
         "indexes": [
             {"name": "label_bg", "columns": ["batch", "grade"]},
             {"name": "label_gn", "columns": ["grade", "note"]},
             {"name": "label_bn", "columns": ["batch", "note"]},
             {"name": "label_bgn", "columns": ["batch", "grade", "note"]},
             {"name": "label_c1", "columns": ["c1", "c2"]}]}],
        "omit": []}


FIXTURES = {
    "blob": {"name": "BLOB 多而键少", "source": _blob_source, "plan": _blob_plan},
    "text": {"name": "索引多而文本宽", "source": _text_source, "plan": _text_plan},
}


def fixture(kind):
    """返回 (源字节, 计划, 目录事实)；计划已绑定来源摘要。"""
    if kind not in FIXTURES:
        raise ValueError(kind)
    spec = FIXTURES[kind]
    data = spec["source"]()
    facts = inspect_image(data)
    source = digest(data)
    return data, spec["plan"](source), {"digest": source, "catalog": facts}


def _normalized(plan):
    """把缺省 cast、required、unique 与 foreign 显式化，供试建脚本使用。"""
    plan = json.loads(json.dumps(plan))
    for table in plan["targets"]:
        table.setdefault("foreign", [])
        for index in table["indexes"]:
            index["unique"] = bool(index.get("unique", False))
        for field in table["columns"]:
            field["required"] = bool(field.get("required", False))
            if "column" in field["from"] and "cast" not in field["from"]:
                field["from"]["cast"] = "keep"
    return plan


CHILD = r'''
import json, os, signal, sqlite3, sys
sys.path.insert(0, cfg_root)
cfg = json.loads(sys.argv[1])
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
if cfg.get("disk_bytes"):
    import resource
    resource.setrlimit(resource.RLIMIT_FSIZE, (cfg["disk_bytes"], cfg["disk_bytes"]))
from tenontrace.ddl import create_indexes, create_table, insert_sql
from tenontrace.projection import projected
from tenontrace.rows import read_rows

source = sqlite3.connect(f'file:{cfg["source"]}?mode=ro', uri=True)
target = sqlite3.connect(cfg["target"], isolation_level=None)
target.execute(f'PRAGMA page_size={cfg["page_size"]}')
target.execute(f'PRAGMA journal_mode={cfg["journal_mode"].upper()}')
target.execute(f'PRAGMA temp_store={cfg["temp_store"].upper()}')
target.execute(f'PRAGMA cache_size=-{cfg["cache_kib"]}')
target.execute('PRAGMA synchronous=OFF')
try:
    target.execute('BEGIN')
    for table in cfg["plan"]["targets"]:
        create_table(target, table)
    if cfg["index_order"] == "first":
        for table in cfg["plan"]["targets"]:
            create_indexes(target, table)
    for table in cfg["plan"]["targets"]:
        origin = cfg["origins"][table["source"]]
        columns = [column["name"] for column in origin["columns"]]
        names = [field["name"] for field in table["columns"]]
        fields = {field["name"]: field for field in table["columns"]}
        sql = insert_sql(table)
        for row in read_rows(source, table["source"], columns, origin["primary_key"]):
            values = dict(zip(columns, row))
            product = [projected(fields[name], values, key=name in table["key"]) for name in names]
            target.execute(sql, product)
    if cfg["index_order"] == "last":
        for table in cfg["plan"]["targets"]:
            create_indexes(target, table)
    target.execute('COMMIT')
    objects = {}
    try:
        for name, pages in target.execute("SELECT name, count(*) FROM dbstat GROUP BY name"):
            objects[name] = pages
    except sqlite3.Error:
        pass
    result = {"ok": True, "final": os.path.getsize(cfg["target"]),
              "pages": target.execute('PRAGMA page_count').fetchone()[0],
              "freelist": target.execute('PRAGMA freelist_count').fetchone()[0],
              "objects": objects}
except sqlite3.Error as exc:
    result = {"ok": False, "error": f"{type(exc).__name__}: {exc}",
              "final": os.path.getsize(cfg["target"]) if os.path.exists(cfg["target"]) else 0}
finally:
    target.close()
    source.close()
print(json.dumps(result))
'''


class _Meter(threading.Thread):
    """扫描目录与子进程临时文件，记录分项峰值；超过总量上限时截停子进程。

    RLIMIT_FSIZE 只限制单个文件。总盘量要用目录合计来模拟：一旦合计超过
    给定上限，就像盘满一样停止写入者。
    """

    def __init__(self, root, pid, limit=None):
        super().__init__(daemon=True)
        self.root = root
        self.pid = pid
        self.limit = limit
        self.stop = False
        self.killed = False
        self.peak = 0
        self.max_parts = {"source": 0, "candidate": 0, "journal": 0, "wal": 0, "temp": 0}
        self.samples = 0

    def scan(self):
        parts = {"source": 0, "candidate": 0, "journal": 0, "wal": 0, "temp": 0}
        for directory, _, files in os.walk(self.root):
            for name in files:
                try:
                    size = os.path.getsize(os.path.join(directory, name))
                except OSError:
                    continue
                if name == "source.sqlite":
                    parts["source"] += size
                elif name.endswith("-journal"):
                    parts["journal"] += size
                elif name.endswith("-wal"):
                    parts["wal"] += size
                elif name.endswith("-shm"):
                    continue
                elif name.endswith(".sqlite"):
                    parts["candidate"] += size
        if self.pid:
            try:
                handles = os.listdir(f"/proc/{self.pid}/fd")
            except (FileNotFoundError, ProcessLookupError):
                handles = []
            for handle in handles:
                try:
                    path = os.readlink(f"/proc/{self.pid}/fd/{handle}")
                    if "etilqs_" not in path:
                        continue
                    parts["temp"] += os.stat(f"/proc/{self.pid}/fd/{handle}").st_size
                except OSError:
                    continue
        return parts

    def run(self):
        while not self.stop:
            parts = self.scan()
            total = sum(parts.values())
            self.samples += 1
            self.peak = max(self.peak, total)
            for key, value in parts.items():
                self.max_parts[key] = max(self.max_parts[key], value)
            if self.limit is not None and total > self.limit and not self.killed:
                self.killed = True
                try:
                    os.kill(self.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
            time.sleep(0.001)


def trial(data, plan, catalogue, strategy, disk_bytes, *, enforce=True, cache_kib=None):
    """在受总量上限约束的临时目录里试建一次。

    enforce 时同时设置单文件上限并把目录合计超过上限视为盘满截停。
    """
    with tempfile.TemporaryDirectory(prefix="tenon-trial-") as work:
        source_path = os.path.join(work, "source.sqlite")
        target_path = os.path.join(work, "candidate.sqlite")
        Path(source_path).write_bytes(data)
        config = {
            "source": source_path, "target": target_path,
            "plan": _normalized(plan),
            "origins": {table["name"]: table for table in catalogue["catalog"]["tables"]},
            "page_size": strategy["page_size"], "journal_mode": strategy["journal_mode"],
            "temp_store": strategy["temp_store"], "index_order": strategy["index_order"],
            "cache_kib": cache_kib if cache_kib is not None else max(1, forecast.DEFAULT_CACHE // 1024),
            "disk_bytes": disk_bytes if enforce else None,
        }
        script = os.path.join(work, "trial.py")
        Path(script).write_text(CHILD.replace("cfg_root", repr(ROOT)))
        process = subprocess.Popen([sys.executable, "-I", script, json.dumps(config)],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        meter = _Meter(work, process.pid, disk_bytes if enforce else None)
        meter.start()
        try:
            stdout, stderr = process.communicate(timeout=180)
        finally:
            meter.stop = True
            meter.join()
        result = json.loads(stdout) if stdout.strip() else {"ok": False, "error": stderr.decode()[:400]}
        if meter.killed:
            result = {"ok": False, "error": f"盘满截停：目录合计超过 {disk_bytes} 字节",
                      "final": result.get("final", 0)}
        result["measured_peak"] = max(meter.peak, sum(meter.scan().values()))
        result["measured_parts"] = meter.max_parts
        result["disk_bytes"] = disk_bytes
        result["killed"] = meter.killed
        return result


def _error(measured, predicted):
    return None if not predicted else round((measured - predicted) / predicted * 100, 2)


def _record(item, outcome, verdict, scenario):
    measured = outcome["measured_peak"]
    return {
        "scenario": scenario, "strategy": item["name"], "label": item["label"], "verdict": verdict,
        "page_size": item["page_size"], "temp_store": item["temp_store"],
        "journal_mode": item["journal_mode"], "index_order": item["index_order"],
        "expected_peak": item["expected_peak"], "bound_peak": item["peak"],
        "measured_peak": measured, "measured_parts": outcome["measured_parts"],
        "candidate": outcome.get("final") or 0, "candidate_predicted": item["candidate"],
        "status": "passed" if outcome.get("ok") else "failed",
        "error_pct": _error(measured, item["expected_peak"]),
        "within_bound": measured <= item["peak"],
        "disk_bytes": outcome["disk_bytes"],
        "error": outcome.get("error"),
    }


def _probe(items):
    """选一条代表策略：优先实测分布口径中期望峰值最小的一条。"""
    ordered = sorted(items, key=lambda entry: (entry["basis"] != "expected", entry["expected_peak"]))
    return ordered[0]


def _spiller(items, page=4096):
    """挑一条会显示排序临时文件的策略：排序落文件、索引后建、页尺寸 4096。"""
    for entry in items:
        if (entry["page_size"] == page and entry["temp_store"] == "file"
                and entry["index_order"] == "last" and entry["basis"] == "expected"):
            return entry
    return None


def calibrate(kinds=("blob", "text")):
    """估算 → 试建 → 误差与边界结论，含一次“盘太小必然失败”的对照。

    场景：
    - 宽裕盘：盘量宽松，验证估算精度；
    - 紧凑盘：盘量贴着上界，验证判定不误报；
    - 小缓存：缩小排序缓存逼出索引构建的临时文件，验证该项估算；
    - 不足盘：盘量明显不够，验证判定与实际失败一致。
    """
    report = {"fixtures": [], "summary": {}}
    errors = []
    bounds = []
    starved = []
    spill_samples = []
    for kind in kinds:
        data, plan, catalogue = fixture(kind)
        base = forecast.estimate(data, plan, catalogue)
        floor = base["minimum"]["peak"]
        small_cache_kib = 128
        scenarios = (
            ("宽裕盘", int(floor * 1.35), None, False),
            ("紧凑盘", int(floor * 1.02), None, False),
            ("小缓存", int(floor * 1.35), small_cache_kib, True),
            ("不足盘", max(256 * 1024, int(floor * 0.6)), None, False),
        )
        fixture_report = {"kind": kind, "name": FIXTURES[kind]["name"],
                          "source_bytes": len(data), "scenarios": [], "trials": []}
        for label, budget, cache_kib, force_spill in scenarios:
            cache = None if cache_kib is None else cache_kib * 1024
            estimate = forecast.estimate(data, plan, catalogue, budget=budget,
                                         **({} if cache is None else {"cache": cache}))
            chosen = estimate["chosen_strategy"]
            target = chosen or _probe(estimate["strategies"])
            forced = None
            if force_spill:
                forced = _spiller(estimate["strategies"])
                if forced is not None:
                    target = forced
            reference = target
            scenario = {
                "label": label, "budget": budget, "verdict": estimate["verdict"],
                "status": estimate["status"], "evidence": estimate["evidence"],
                "chosen": None if forced is None else forced["name"],
                "chosen_label": None if forced is None else forced["label"],
                "planned": estimate["chosen"],
                "cache_kib": cache_kib,
                "expected_peak": reference["expected_peak"], "bound_peak": reference["peak"],
                "stages": forecast.stages(target), "recommendation": estimate["recommendation"],
                "forced_spill": forced is not None,
            }
            expected_pass = chosen is not None or forced is not None
            outcome = trial(data, plan, catalogue, target, budget, cache_kib=cache_kib)
            record = _record(target, outcome, "fit" if expected_pass else "starved", label)
            if not expected_pass and outcome.get("ok"):
                # 盘量判定失败但实际写完：用同一策略在不设上限时复测真实峰值，
                # 以便把“估算判得太保守”与“模拟盘未截停”分开。
                replay = trial(data, plan, catalogue, target, budget, enforce=False, cache_kib=cache_kib)
                record["measured_peak"] = replay["measured_peak"]
                record["measured_parts"] = replay["measured_parts"]
                record["replay"] = True
            record["index_build"] = target["index_build"]
            fixture_report["trials"].append(record)
            scenario["measured_peak"] = record["measured_peak"]
            scenario["verified"] = record["status"] == ("passed" if expected_pass else "failed")
            if force_spill and forced is not None:
                measured_temp = record["measured_parts"]["temp"]
                scenario["measured_temp"] = measured_temp
                scenario["predicted_spill"] = forced["index_build"]
                scenario["spill_detected"] = measured_temp > 0
                # 排序文件存活时间短，1 毫秒采样可能错过；只在采到时计误差。
                scenario["spill_error_pct"] = (
                    None if not measured_temp or not forced["index_build"]
                    else round((measured_temp - forced["index_build"]) / forced["index_build"] * 100, 2))
                if measured_temp:
                    spill_samples.append(measured_temp <= forced["index_build_bound"])
            if expected_pass:
                scenario["error_pct"] = record["error_pct"]
                if record["error_pct"] is not None:
                    errors.append(abs(record["error_pct"]))
                bounds.append(record["within_bound"])
            else:
                scenario["error_pct"] = None
                starved.append(record["status"] == "failed")
                scenario["error"] = record["error"]
            fixture_report["scenarios"].append(scenario)
        report["fixtures"].append(fixture_report)
    report["summary"] = {
        "fixtures": len(kinds),
        "max_abs_error_pct": round(max(errors), 2) if errors else None,
        "spill_sampled": bool(spill_samples),
        "spill_bound_holds": all(spill_samples) if spill_samples else None,
        "mean_abs_error_pct": round(sum(errors) / len(errors), 2) if errors else None,
        "bounds_hold": all(bounds) if bounds else None,
        "starved_failed": all(starved) if starved else None,
        "accuracy_ok": (max(errors) <= ACCURACY_LIMIT) if errors else None,
        "accuracy_limit_pct": ACCURACY_LIMIT,
        "spill_note": ("排序临时文件存活短暂，1 毫秒采样可能只捕到写入中的大小；"
                       "因此只校验实测不超过预测（上界性质），不追逐步长误差。"),
    }
    return report
