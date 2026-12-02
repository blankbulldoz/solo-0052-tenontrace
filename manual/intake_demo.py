"""走真实入口验证三个样例的接入结论（HTTP 版，与网页/运维操作同一条路径）。

运行方式（在仓库根目录）：
    python3 -I manual/intake_demo.py

脚本在临时目录启动一个真实工作台 HTTP 服务，通过 /api/cartridges
（Content-Type: application/vnd.sqlite3）上传样例字节，并断言：

  案例 1 正常复合键库      -> 200 登记，目录事实完整，冻结计划+演练通过，指纹可核对
  案例 2 NULL 键原库       -> 400 source_null_key；其整理库 200 可登记
  案例 3 视图/触发器原库   -> 400 schema_object；其整理库 200 可登记
  附：WAL 头快照           -> 400 sqlite_journal

不向项目目录写入任何持久状态；控制库落在 TemporaryDirectory。
"""
import json
import sys
import tempfile
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

# -I 隔离模式不自动加入当前目录，显式把仓库根目录放进 sys.path。
REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tenontrace.control import Control
from tenontrace.http import make_server
from tenontrace.store import Store

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"


def request(base, path, data=None, *, expected=200):
    headers = {}
    if isinstance(data, dict):
        data = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    elif data is not None:
        headers["Content-Type"] = "application/vnd.sqlite3"
    try:
        response = urlopen(Request(base + path, data=data, headers=headers), timeout=15)
    except HTTPError as exc:
        response = exc
    with response:
        body = response.read()
        if response.status != expected:
            raise AssertionError(
                f"{path} 期望 {expected} 实际 {response.status}: {body[:500]!r}")
        return body if expected == 200 and response.headers.get_content_type() == "application/vnd.sqlite3" \
            else json.loads(body)


def start_server(state_path: Path):
    from tenontrace.http import make_server as make
    server = make("127.0.0.1", 0, Store(Control(state_path)), quiet=True)
    thread = Thread(target=server.serve_forever, daemon=True,
                    kwargs={"poll_interval": 0.05})
    thread.start()
    return server, f"http://127.0.0.1:{server.server_port}", thread


def upload(base, path: Path, *, expected):
    return request(base, "/api/cartridges", path.read_bytes(), expected=expected)


def keep_blueprint(source_digest: str, catalog: dict, title: str) -> dict:
    """根据来源目录自动生成 keep 投影计划：每张源表 -> 同名加 t_ 前缀的目标表。"""
    targets = []
    for table in catalog["tables"]:
        cols = [{"name": c["name"], "kind": "ANY",
                 "from": {"column": c["name"], "cast": "keep"}}
                for c in table["columns"]]
        target = {"name": "t_" + table["name"][:38],
                  "source": table["name"], "key": table["primary_key"],
                  "columns": cols}
        targets.append(target)
    return {"source": source_digest, "title": title, "targets": targets, "omit": []}


def main():
    c1 = FIXTURES / "case1_clean_composite.sqlite"
    c2 = FIXTURES / "case2_null_key.sqlite"
    c2f = FIXTURES / "case2_null_key_fixed.sqlite"
    c3 = FIXTURES / "case3_views_triggers.sqlite"
    c3f = FIXTURES / "case3_views_triggers_flat.sqlite"
    wal = FIXTURES / "wal_demo.sqlite"

    with tempfile.TemporaryDirectory(prefix="tenon-intake-") as tmp:
        server, base, thread = start_server(Path(tmp) / "control.sqlite")
        try:
            print("================ 案例 1：正常复合键库（期望直接接入）================")
            ok = upload(base, c1, expected=200)
            digest1 = ok["digest"]
            print(f"  登记成功 digest={digest1[:16]}… 总行数={ok['catalog']['total_rows']}")
            for table in ok["catalog"]["tables"]:
                print(f"  - {table['name']}: pk={table['primary_key']} "
                      f"without_rowid={table['without_rowid']} 索引数={len(table['indexes'])} "
                      f"外键数={len(table['foreign_keys'])}")
            # 样本行入口同样可读。
            sample = request(base, f"/api/cartridges/{digest1}/rows/kiln_chamber")
            print(f"  样本行接口 kiln_chamber: total={sample['total']} 首行={sample['rows'][0]}")

            # 冻结 keep 计划并演练，验证端到端写入与重读指纹。
            plan = keep_blueprint(digest1, ok["catalog"], "案例1等价重建")
            frozen = request(base, "/api/blueprints", plan)
            print(f"  冻结计划 id={frozen['id']} 影响报告行数={frozen['impact']['rows_copied']}")
            rehearse = request(base, f"/api/blueprints/{frozen['id']}/rehearse", {})
            receipt = rehearse["receipt"]
            assert receipt["status"] == "passed", receipt
            print(f"  演练 status={receipt['status']}")
            for item in receipt["tables"]:
                print(f"    表 {item['table']}: rows={item['rows']} "
                      f"content_sha256={item['content_sha256'][:16]}…")
            # 重复上传同字节 -> 同一来源（按 SHA-256 去重）。
            again = upload(base, c1, expected=200)
            assert again["digest"] == digest1
            print("  重复上传去重: 同一 digest，符合事实")

            print("\n============ 案例 2：NULL 主键分量（原库拒绝，整理库接入）============")
            blocked2 = upload(base, c2, expected=400)
            print(f"  原库被拒 code={blocked2['error']['code']} "
                  f"details={blocked2['error']['details']}")
            assert blocked2["error"]["code"] == "source_null_key"
            fixed2 = upload(base, c2f, expected=200)
            print(f"  整理库登记成功 digest={fixed2['digest'][:16]}… "
                  f"表={[t['name'] for t in fixed2['catalog']['tables']]}")

            print("\n============ 案例 3：视图/触发器（原库拒绝，整理库接入）============")
            blocked3 = upload(base, c3, expected=400)
            print(f"  原库被拒 code={blocked3['error']['code']} "
                  f"details={blocked3['error']['details']}")
            assert blocked3["error"]["code"] == "schema_object"
            fixed3 = upload(base, c3f, expected=200)
            print(f"  整理库登记成功 digest={fixed3['digest'][:16]}… "
                  f"表={[t['name'] for t in fixed3['catalog']['tables']]}")
            plan3 = keep_blueprint(fixed3["digest"], fixed3["catalog"], "案例3物化整理")
            frozen3 = request(base, "/api/blueprints", plan3)
            rehearse3 = request(base, f"/api/blueprints/{frozen3['id']}/rehearse", {})
            assert rehearse3["receipt"]["status"] == "passed"
            print(f"  整理库演练 status={rehearse3['receipt']['status']}，"
                  f"物化表已作为普通表参与指纹核对")

            print("\n============ 附：WAL 文件头（入口在文件头即拒绝）============")
            blocked_wal = upload(base, wal, expected=400)
            print(f"  WAL 快照被拒 code={blocked_wal['error']['code']} "
                  f"message={blocked_wal['error']['message']}")
            assert blocked_wal["error"]["code"] == "sqlite_journal"

            print("\n全部入口断言通过。")
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    sys.exit(main())
