"""应用事务合同演示：在同一版应用的源端与目标端之间逐条执行语句对。

用法：
    python3 -m examples.contracts          # 跑完整合同组并打印可重跑报告
    python3 -m examples.contracts --json   # 只输出机器可读 JSON

合同组覆盖：
  C1 先登记再查询      日常收料写入 + 回查，源端 furnace/ingot 对目标端 heat_cell/cast_piece
  C2 复合外键          复合键 (cell,epoch) 的立即拒绝与重复提交幂等
  C3 冲突后查询        拒收后应用立即查询，确认两侧可见集合一致
  C4 事务内中间态      观察连接看不到未提交行，ROLLBACK 后中间态消失
  C5 延后到提交检查    PRAGMA defer_foreign_keys 下中间态可见、提交才报错并整体回滚
  D1 STRICT 类型分歧   旧版应用的非数字文本负载：源端接受、目标端 STRICT 拒收（预期 divergent）
所有合同都在临时控制库内对不可变来源镜像和封存候选执行，重复运行得到相同的状态与归因。
"""
import argparse
import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tenontrace.control import Control
from tenontrace.http import make_server
from tenontrace.sample_data import example_blueprint, raw_example
from tenontrace.store import Store


@contextmanager
def workbench(state):
    with make_server("127.0.0.1", 0, Store(Control(state)), quiet=True) as server:
        thread = Thread(target=server.serve_forever, daemon=True, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def request(base, path, data=None, *, expected=200, binary=False, raw=False):
    if binary:
        headers = {"Content-Type": "application/vnd.sqlite3"}
        body = data
    else:
        headers = {"Content-Type": "application/json"}
        body = json.dumps(data).encode() if data is not None else None
    try:
        response = urlopen(Request(base + path, data=body, headers=headers), timeout=10)
    except HTTPError as exc:
        response = exc
    with response:
        payload = response.read()
        if response.status != expected:
            raise RuntimeError((path, response.status, expected, payload[:1000]))
        return payload if raw else json.loads(payload)


def bootstrap(base):
    """登记铸样库、冻结计划、演练并封存，返回来源摘要与封存编号。"""
    cartridge = request(base, "/api/cartridges", raw_example(), binary=True)
    source = cartridge["digest"]
    draft = example_blueprint(source)
    blueprint = request(base, "/api/blueprints", draft)
    rehearsal = request(base, f"/api/blueprints/{blueprint['id']}/rehearse", {})
    assert rehearsal["receipt"]["status"] == "passed"
    imprint = request(base, f"/api/rehearsals/{rehearsal['id']}/seal", {})
    # 复合外键是本合同组的事实前提。
    tables = {table["name"]: table for table in cartridge["catalog"]["tables"]}
    assert tables["ingot"]["foreign_keys"][0]["references"] == ["cell", "epoch"]
    return source, imprint["id"]


def pair(step_id, source_sql, target_sql, *, name="", params=None, observer=False, compare="exact"):
    step = {"kind": "pair", "id": step_id, "source": source_sql, "target": target_sql}
    if name:
        step["name"] = name
    if params is not None:
        step["params"] = params
    if observer:
        step["observer"] = True
    if compare != "exact":
        step["compare"] = compare
    return step


def contracts(source, imprint):
    return [
        # C1 先登记再查询：日常收料写入后，应用立刻回查。
        {"source": source, "imprint": imprint, "title": "C1 先登记再查询（日常收料）", "steps": [
            pair("c1-q0", "SELECT count(*) FROM furnace", "SELECT count(*) FROM heat_cell", name="登记前炉位计数"),
            pair("c1-i1",
                 "INSERT INTO furnace(cell,epoch,note) VALUES ('t9',9,'新增炉位')",
                 "INSERT INTO heat_cell(cell,epoch,note) VALUES ('t9',9,'新增炉位')", name="登记炉位"),
            pair("c1-i2",
                 "INSERT INTO ingot(serial,cell,epoch,mass_text,batch_ref) VALUES (501,'t9',9,'1310','jade')",
                 "INSERT INTO cast_piece(serial,cell,epoch,mass_mg,batch_ref,unit) "
                 "VALUES (501,'t9',9,1310,'jade','mg')", name="登记锭样（含文本转整数投影）"),
            pair("c1-q1",
                 "SELECT mass_text AS mass FROM ingot WHERE serial=501",
                 "SELECT mass_mg AS mass FROM cast_piece WHERE serial=501",
                 name="登记后回查质量（列改名+文本转整数投影）", compare="semantic"),
            pair("c1-q2",
                 "SELECT f.note FROM ingot i JOIN furnace f ON i.cell=f.cell AND i.epoch=f.epoch WHERE i.serial=501",
                 "SELECT f.note FROM cast_piece i JOIN heat_cell f ON i.cell=f.cell AND i.epoch=f.epoch "
                 "WHERE i.serial=501", name="按复合外键回查炉位备注"),
        ]},
        # C2 复合外键 + 重复提交：立即外键拒收，主键重复也拒收。
        {"source": source, "imprint": imprint, "title": "C2 复合外键与重复提交", "steps": [
            pair("c2-fk1",
                 "INSERT INTO ingot(serial,cell,epoch,mass_text) VALUES (601,'zz',99,'10')",
                 "INSERT INTO cast_piece(serial,cell,epoch,mass_mg,unit) VALUES (601,'zz',99,10,'mg')",
                 name="引用不存在的复合父键（应立即拒绝）", compare="semantic"),
            pair("c2-ok",
                 "INSERT INTO furnace(cell,epoch,note) VALUES ('u7',5,'合格炉位')",
                 "INSERT INTO heat_cell(cell,epoch,note) VALUES ('u7',5,'合格炉位')", name="先补齐父键"),
            pair("c2-fk2",
                 "INSERT INTO ingot(serial,cell,epoch,mass_text) VALUES (602,'u7',5,'20')",
                 "INSERT INTO cast_piece(serial,cell,epoch,mass_mg,unit) VALUES (602,'u7',5,20,'mg')",
                 name="父键存在后登记成功"),
            pair("c2-dup",
                 "INSERT INTO ingot(serial,cell,epoch,mass_text) VALUES (602,'u7',5,'20')",
                 "INSERT INTO cast_piece(serial,cell,epoch,mass_mg,unit) VALUES (602,'u7',5,20,'mg')",
                 name="同一请求重复提交（主键冲突应拒绝）", compare="semantic"),
            pair("c2-fk3",
                 "INSERT INTO assay(serial,reading,memo) VALUES (602,1,'首检')",
                 "INSERT INTO assay_log(serial,reading,memo) VALUES (602,1,'首检')", name="子表登记检测"),
            pair("c2-fk4",
                 "INSERT INTO assay(serial,reading,memo) VALUES (999,1,'孤儿子表')",
                 "INSERT INTO assay_log(serial,reading,memo) VALUES (999,1,'孤儿子表')",
                 name="检测单引用不存在锭样（外键拒绝）", compare="semantic"),
        ]},
        # C3 冲突后查询：拒收不得留下部分行，应用回查看到相同集合。
        {"source": source, "imprint": imprint, "title": "C3 冲突后查询", "steps": [
            pair("c3-bad",
                 "INSERT INTO ingot(serial,cell,epoch,mass_text) VALUES (701,'zz',99,'10')",
                 "INSERT INTO cast_piece(serial,cell,epoch,mass_mg,unit) VALUES (701,'zz',99,10,'mg')",
                 name="触发外键冲突", compare="semantic"),
            pair("c3-q1",
                 "SELECT count(*) FROM ingot WHERE serial=701",
                 "SELECT count(*) FROM cast_piece WHERE serial=701", name="冲突后回查拒收行（应为 0）"),
            pair("c3-q2",
                 "SELECT count(*) FROM ingot", "SELECT count(*) FROM cast_piece", name="冲突后总量保持一致"),
        ]},
        # C4 事务内中间态 + 回滚：观察连接在提交前看不到，回滚后消失。
        {"source": source, "imprint": imprint, "title": "C4 事务内中间态与回滚", "steps": [
            {"kind": "begin", "id": "c4-begin", "name": "打开应用事务"},
            pair("c4-ins",
                 "INSERT INTO furnace(cell,epoch,note) VALUES ('v8',6,'事务内炉位')",
                 "INSERT INTO heat_cell(cell,epoch,note) VALUES ('v8',6,'事务内炉位')",
                 name="事务内登记"),
            pair("c4-self",
                 "SELECT count(*) FROM furnace WHERE cell='v8'",
                 "SELECT count(*) FROM heat_cell WHERE cell='v8'", name="执行连接看得到中间态"),
            pair("c4-obs",
                 "SELECT count(*) FROM furnace WHERE cell='v8'",
                 "SELECT count(*) FROM heat_cell WHERE cell='v8'", observer=True,
                 name="观察连接在提交前看不到中间态"),
            {"kind": "rollback", "id": "c4-rollback", "name": "应用回滚"},
            pair("c4-after",
                 "SELECT count(*) FROM furnace WHERE cell='v8'",
                 "SELECT count(*) FROM heat_cell WHERE cell='v8'", name="回滚后中间态消失（应为 0）"),
        ]},
        # C5 延后到提交检查：事务内允许悬挂子行，提交时整体失败并回滚。
        {"source": source, "imprint": imprint, "title": "C5 延后到提交检查的外键", "steps": [
            {"kind": "begin", "id": "c5-begin", "name": "打开应用事务"},
            {"kind": "pragma", "id": "c5-defer", "name": "声明本事务延后外键检查",
             "source": "PRAGMA defer_foreign_keys=ON", "target": "PRAGMA defer_foreign_keys=ON"},
            pair("c5-child",
                 "INSERT INTO ingot(serial,cell,epoch,mass_text) VALUES (801,'ww',40,'30')",
                 "INSERT INTO cast_piece(serial,cell,epoch,mass_mg,unit) VALUES (801,'ww',40,30,'mg')",
                 name="延后模式下悬挂子行可写入"),
            pair("c5-mid",
                 "SELECT count(*) FROM ingot WHERE serial=801",
                 "SELECT count(*) FROM cast_piece WHERE serial=801", name="提交前中间态对执行连接可见（应为 1）"),
            {"kind": "commit", "id": "c5-commit", "name": "提交时才检查外键（应失败）"},
            {"kind": "rollback", "id": "c5-rollback", "name": "失败后显式回滚"},
            pair("c5-after",
                 "SELECT count(*) FROM ingot WHERE serial=801",
                 "SELECT count(*) FROM cast_piece WHERE serial=801", name="回滚后悬挂行消失（应为 0）"),
        ]},
        # D1 预期分歧：旧版应用把非数字文本写进质量字段，STRICT 目标端拒绝而旧库接受。
        {"source": source, "imprint": imprint, "title": "D1 旧文本负载触发 STRICT 类型分歧（预期 divergent）", "steps": [
            pair("d1-bad",
                 "INSERT INTO ingot(serial,mass_text) VALUES (901,'待定')",
                 "INSERT INTO cast_piece(serial,mass_mg,unit) VALUES (901,'待定','mg')",
                 name="非数字文本写入质量字段"),
            pair("d1-q",
                 "SELECT count(*) FROM ingot WHERE serial=901",
                 "SELECT count(*) FROM cast_piece WHERE serial=901", name="分歧后的可见行数"),
        ]},
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="输出完整机器可读报告")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="tenon-contract-") as tmp:
        state = Path(tmp) / "control.sqlite"
        with workbench(state) as base:
            source, imprint = bootstrap(base)
            definitions = contracts(source, imprint)
            saved = [request(base, "/api/contracts", definition) for definition in definitions]
            # 可重跑：同一份原始定义再执行一次，状态必须完全一致。
            rerun = [request(base, "/api/contracts", definition) for definition in definitions]
            assert [r["report"]["status"] for r in rerun] == [r["report"]["status"] for r in saved]
            assert [r["report"]["divergent_steps"] for r in rerun] == \
                   [r["report"]["divergent_steps"] for r in saved]
            reports = [request(base, f"/api/contracts/{entry['id']}") for entry in saved]
    if args.json:
        print(json.dumps(reports, ensure_ascii=False, indent=2))
        return
    for report in reports:
        body = report["report"]
        print(f"\n=== 合同 {report['id']} · {body['title']} -> {body['status'].upper()} ===")
        for step in body["steps"]:
            src, tgt = step["source"], step["target"]
            mark = "DIVERGE" if step["divergent"] else "ok"
            line = f"[{mark:7}] {step['id']:11} {step['kind']:8} 阶段={src['phase']:<22} " \
                   f"源 ok={src['ok']} 行={src['rowcount']} | 目标 ok={tgt['ok']} 行={tgt['rowcount']}"
            print(line)
            if step["divergent"]:
                for diff in step["diffs"]:
                    print(f"            └─ 差异类型 {diff['kind']}: {json.dumps(diff, ensure_ascii=False)}")
            if src["error"] or tgt["error"]:
                print(f"            源错误={src['error']}")
                print(f"            目标错误={tgt['error']}")
            if src.get("observer") is not None or tgt.get("observer") is not None:
                print(f"            执行连接中间态={src['rows']} 观察连接={src.get('observer')} / {tgt.get('observer')}")
    print("\n合同组结论：")
    for report in reports:
        body = report["report"]
        print(f"  {report['id']}: {body['status']:<10} 分歧步骤={len(body['divergent_steps'])}  {body['title']}")
    print(f"\n来源镜像 sha256={source}")
    print(f"封存候选编号={imprint} 候选 sha256={reports[0]['report']['imprint']}")
    print("重跑校验：再次提交全部合同，状态与差异归因完全一致。")


if __name__ == "__main__":
    main()
