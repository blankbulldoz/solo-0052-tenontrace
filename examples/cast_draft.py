"""用两份结构相同的铸样库实跑「从样本提出冻结计划草案」。

流程：

1. 登记首批与次批铸样库，确认目录结构指纹相同。
2. 对首批提出草案，区分受来源约束保证的建议与仅首批数据成立的归纳建议。
3. 接受可冻结的规则、把未接受的歧义留待复核，把接受结果冻结成计划并演练通过。
4. 携带首批草案对次批复核：前导零、混合存储类型、复合键成员空值各自定位反例到源键。
5. 已冻结计划不被改写；次批只产出新的草案，歧义需人工复核后另冻新版本。

运行：python3 -m examples.cast_draft
"""
import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tenontrace.cast_samples import foundry_first, foundry_second
from tenontrace.control import Control
from tenontrace.http import make_server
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


def request(base, path, data=None, *, expected=200):
    headers = {}
    if data is not None:
        data = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    try:
        response = urlopen(Request(base + path, data=data, headers=headers), timeout=8)
    except HTTPError as exc:
        response = exc
    with response:
        body = response.read()
        if response.status != expected:
            raise RuntimeError((path, response.status, expected, body[:1000]))
        return json.loads(body)


def index(draft):
    return {item["id"]: item for item in draft["suggestions"]}


def post_raw(base, path, data):
    req = Request(base + path, data=data, headers={"Content-Type": "application/vnd.sqlite3"})
    with urlopen(req, timeout=8) as response:
        return json.loads(response.read())


def run():
    with TemporaryDirectory(prefix="tenon-cast-") as tmp:
        state = Path(tmp) / "control.sqlite"
        with workbench(state) as base:
            first_image, second_image = foundry_first(), foundry_second()
            first = post_raw(base, "/api/cartridges", first_image)
            second = post_raw(base, "/api/cartridges", second_image)
            first_id, second_id = first["digest"], second["digest"]

            # 1. 结构指纹相同，行内容不同 -----------------------------------
            assert first_id != second_id
            draft_one = request(base, f"/api/cartridges/{first_id}/draft", {})
            draft_two_probe = request(base, f"/api/cartridges/{second_id}/draft", {})
            assert draft_one["structure"] == draft_two_probe["structure"]

            # 2. 首批建议：约束保证 vs 仅首批成立 ----------------------------
            one = index(draft_one)
            guaranteed = [item for item in draft_one["suggestions"] if item["basis"] == "constraint"]
            observed = [item for item in draft_one["suggestions"] if item["basis"] == "observed"]
            assert guaranteed and observed
            assert all(item["state"] in {"guaranteed", "advisory", "unsupported", "covered_by_key"}
                       for item in guaranteed)
            assert all(item["state"] in {"supported", "inconclusive", "contradicted"} for item in observed)
            # STRICT 炉位表的列类型受约束保证；无类型声明的 grade 只是亲和性提示
            assert one["furnace:cell:column_kind"]["state"] == "guaranteed"
            assert one["ingot:grade:column_kind"]["state"] == "advisory"
            # 首批里待复核的四条归纳都暂时成立，反例为空
            for suggestion_id in ("ingot:mass_text:column_cast",
                                  "ingot:cell:required:observed",
                                  "ingot:grade:column_kind:observed",
                                  "ingot:heat_code:unique_value"):
                assert one[suggestion_id]["state"] == "supported"
                assert not one[suggestion_id]["counterexamples"]
            # 首批已有的反例（如可空列出现空值、非键列重复）同样能定位到源键
            memo_required = one["assay:memo:required:observed"]
            assert memo_required["state"] == "contradicted"
            assert memo_required["counterexamples"][0]["source_key"][0] == ["integer", "401"]
            batch_unique = one["ingot:batch_ref:unique_value"]
            assert batch_unique["state"] == "contradicted"
            assert {entry["source_key"][0][1] for entry in batch_unique["counterexamples"]} >= {"401", "402"}

            # 3. 接受规则并冻结；未接受的歧义留待复核 ------------------------
            decisions = {
                "ingot:mass_text:column_cast": "accept",       # 规范整数文本 -> INTEGER
                "ingot:cell:required:observed": "defer",       # 复合键成员空值问题，留给次批
                "ingot:grade:column_kind:observed": "defer",   # 混合存储类型问题，留给次批
                "ingot:heat_code:unique_value": "defer",       # 唯一性只在首批成立，先不冻
            }
            accepted = request(base, f"/api/cartridges/{first_id}/draft", {"decisions": decisions})
            accepted_idx = index(accepted)
            assert accepted_idx["ingot:mass_text:column_cast"]["decision"] == "accept"
            # 未接受的歧义带着 defer 决定进入下一份输入复核，不进入冻结计划
            for suggestion_id in ("ingot:cell:required:observed",
                                  "ingot:grade:column_kind:observed",
                                  "ingot:heat_code:unique_value"):
                assert accepted_idx[suggestion_id]["decision"] == "defer"
            # 未接受的唯一性归纳不进入冻结计划
            assert "uq_ingot_heat_code" not in json.dumps(accepted["plan"])
            frozen = request(base, "/api/blueprints", accepted["plan"])
            blueprint_id = frozen["id"]
            cast_field = next(col for target in frozen["plan"]["targets"] if target["name"] == "ingot"
                              for col in target["columns"] if col["name"] == "mass_text")
            assert cast_field["kind"] == "INTEGER" and cast_field["from"]["cast"] == "text_integer"
            rehearsal = request(base, f"/api/blueprints/{blueprint_id}/rehearse", {})
            assert rehearsal["receipt"]["status"] == "passed"

            # 4. 携带首批已决定草案对次批复核（首批决定随 prior 自动沿用） ----
            review = request(base, f"/api/cartridges/{second_id}/draft", {"prior": accepted})
            two = index(review)
            assert review["review"] is not None and review["review"]["same_structure"]
            # 首批接受的 text_integer 被次批反例推翻，决定自动降级为待复核
            assert "ingot:mass_text:column_cast" in review["invalidated_accepts"]
            assert two["ingot:mass_text:column_cast"]["decision"] == "pending"
            contradicted_ids = {entry["id"] for entry in review["contradicted"]}
            assert {
                "ingot:mass_text:column_cast",       # 前导零 '07' 非规范整数
                "ingot:grade:column_kind:observed",  # 文本与整数混合存储
                "ingot:cell:required:observed",      # 复合外键成员 cell 为空
            } <= contradicted_ids
            # 反例可定位到源键
            cast_case = two["ingot:mass_text:column_cast"]["counterexamples"][0]
            assert cast_case["value"] == "07" and cast_case["source_key"] == [["integer", "502"]]
            grade_case = two["ingot:grade:column_kind:observed"]["counterexamples"]
            classes = {entry["storage_class"] for entry in grade_case}
            assert classes == {"str", "int"}
            null_case = two["ingot:cell:required:observed"]["counterexamples"][0]
            assert null_case["source_key"] == [["integer", "504"]]
            # 约束类建议跨批仍然保证，不会被数据推翻
            assert all(two[item["id"]]["state"] in {"guaranteed", "advisory", "unsupported", "covered_by_key"}
                       for item in guaranteed)
            # 仍被两批数据支持的归纳项进入 confirmed（主键列恒非空）
            assert "ingot:serial:required:observed" in review["review"]["confirmed"]
            assert two["ingot:serial:required:observed"]["state"] == "supported"

            # 5. 不能接受已被推翻的建议；已冻结计划保持原样 ------------------
            refused = request(base, f"/api/cartridges/{second_id}/draft",
                              {"prior": accepted,
                               "decisions": {"ingot:grade:column_kind:observed": "accept"}},
                              expected=400)
            assert refused["error"]["code"] == "draft_accept"
            # 未知建议编号的决定同样被拒，不会静默丢弃
            unknown = request(base, f"/api/cartridges/{second_id}/draft",
                              {"decisions": {"ingot:ghost:unique_value": "defer"}}, expected=400)
            assert unknown["error"]["code"] == "draft_decision"
            unchanged = request(base, f"/api/blueprints/{blueprint_id}")
            assert unchanged["plan"] == frozen["plan"]
            # 次批草案默认不携带被推翻的转换：mass_text 回到 TEXT/keep
            safe_plan = review["plan"]
            safe_ingot = next(target for target in safe_plan["targets"] if target["name"] == "ingot")
            safe_mass = next(col for col in safe_ingot["columns"] if col["name"] == "mass_text")
            assert safe_mass["kind"] == "TEXT" and safe_mass["from"] == {"column": "mass_text", "cast": "keep"}

            return {
                "first_source": first_id,
                "second_source": second_id,
                "structure": draft_one["structure"],
                "constraint_suggestions": len(guaranteed),
                "observed_suggestions": len(observed),
                "frozen_blueprint": blueprint_id,
                "rehearsal": rehearsal["receipt"]["status"],
                "contradicted": sorted(contradicted_ids),
                "pending_recheck": review["pending_recheck"],
            }


def main():
    print(json.dumps(run(), ensure_ascii=False, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
