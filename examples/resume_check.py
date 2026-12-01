"""区间续传的独立验收脚本。

用一个与服务端实现无关的 urllib 客户端验证：区间语义、中断重试、通道切换后的
身份保护、越界拒绝、旧版本固定地址续传，以及最终字节摘要。下载过程中注入
中途断连和请求头过滤，模拟“下载到一半断开、期间通道换到另一个候选”。

运行：python3 -m examples.resume_check
"""

import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tenontrace.control import Control
from tenontrace.engine import image_connection
from tenontrace.http import make_server
from tenontrace.store import Store
from tenontrace.wire import digest

from .resume_client import IdentityChanged, RangeUnsupported, ResumableClient, parse_content_range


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


def request(base, path, data=None):
    headers = {}
    if isinstance(data, dict):
        data = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    else:
        headers["Content-Type"] = "application/vnd.sqlite3"
    with urlopen(Request(base + path, data=data, headers=headers), timeout=8) as response:
        return json.loads(response.read())


class FlakyResponse:
    """读到预算字节后抛出断连，模拟传输中途断开。"""

    def __init__(self, response, budget, seen):
        self._response = response
        self._budget = budget
        self._seen = seen
        self.status = response.status
        self.headers = response.headers

    def read(self, amount=-1):
        if self._budget is not None:
            if self._seen[0] >= self._budget:
                raise ConnectionResetError("连接在传输中途被对端重置。")
            if amount is None or amount < 0 or amount > self._budget - self._seen[0]:
                amount = self._budget - self._seen[0]
        chunk = self._response.read(amount)
        if chunk and self._budget is not None:
            self._seen[0] += len(chunk)
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return self._response.close()


class FlakyOpener:
    """第一次响应在 fail_after 字节后断连，之后恢复正常；记录请求头。"""

    def __init__(self, fail_after):
        self.fail_after = fail_after
        self.armed = True
        self.calls = []

    def __call__(self, req, timeout=8):
        self.calls.append({key: value for key, value in req.header_items()})
        if not self.armed:
            return urlopen(req, timeout=timeout)
        response = urlopen(req, timeout=timeout)
        self.armed = False
        return FlakyResponse(response, self.fail_after, [0])


class HeaderFilterOpener:
    """剥掉续传身份头，模拟客户端身份声明无法送达服务端。"""

    def __init__(self, dropped):
        self.dropped = dropped

    def __call__(self, req, timeout=8):
        for name in self.dropped:
            req.headers.pop(name.capitalize(), None)
            req.unredirected_hdrs.pop(name.capitalize(), None)
        return urlopen(req, timeout=timeout)


def build_fixture(base):
    demo = request(base, "/api/example", {})
    source = demo["cartridge"]["digest"]
    blueprint = request(base, "/api/blueprints", demo["blueprint"])
    rehearsal = request(base, f"/api/blueprints/{blueprint['id']}/rehearse", {})
    imprint = request(base, f"/api/rehearsals/{rehearsal['id']}/seal", {})
    lane = request(base, "/api/lanes", {"name": "pilot", "source": source})
    origin = urlopen(Request(base + f"/api/cartridges/{source}/image")).read()
    candidate = urlopen(Request(base + f"/api/imprints/{imprint['id']}/image")).read()
    assert digest(origin) == source and digest(candidate) == imprint["checksum"]
    return {
        "source": source,
        "imprint_id": imprint["id"],
        "candidate": imprint["checksum"],
        "lane": lane["name"],
        "origin": origin,
        "candidate_bytes": candidate,
    }


def check_ranges(base, fixture):
    """区间、后缀、完整回退、越界和 If-Range 身份判定。"""
    client = ResumableClient(base)
    size = len(fixture["origin"])
    image_path = f"/api/cartridges/{fixture['source']}/image"

    full, data = client.fetch_range(image_path)
    assert full.status == 200 and full.accept_ranges == "bytes"
    assert full.length == size and data == fixture["origin"]
    assert full.etag == f'"{fixture["source"]}"'

    head, head_bytes = client.fetch_range(image_path, start=0)
    assert head.status == 206 and head.length == size
    assert head.content_range == f"bytes 0-{size - 1}/{size}"
    assert head_bytes == fixture["origin"]

    probe, first = client.fetch_range(image_path, start=100)
    assert probe.status == 206 and probe.length == size - 100
    assert parse_content_range(probe.content_range) == (100, size - 1, size)
    assert first == fixture["origin"][100:]

    probe, tail = client.fetch_range(image_path, suffix=50)
    assert probe.status == 206 and probe.length == 50
    assert parse_content_range(probe.content_range) == (size - 50, size - 1, size)
    assert tail == fixture["origin"][-50:]

    # 无法解析的 Range 必须回退完整 200，而不是报错。
    req = Request(base + image_path, headers={"Range": "bytes=abc-def"})
    with urlopen(req) as response:
        assert response.status == 200 and response.read() == fixture["origin"]

    # 越界区间明确 416，并带回当前镜像长度。
    try:
        client.fetch_range(image_path, start=size)
    except RangeUnsupported:
        pass
    else:
        raise AssertionError("越界区间应返回 416。")
    try:
        urlopen(Request(base + image_path, headers={"Range": f"bytes={size}-"}), timeout=8)
    except HTTPError as exc:
        assert exc.code == 416 and exc.headers["Content-Range"] == f"bytes */{size}"
        assert exc.headers["Accept-Ranges"] == "bytes"
        assert json.loads(exc.read())["error"]["code"] == "range_unsatisfiable"
    else:
        raise AssertionError("越界区间应返回 416。")

    # If-Range 身份一致才给余段，不一致就完整重下。
    matched, matched_bytes = client.fetch_range(
        image_path, start=100, if_range=f'"{fixture["source"]}"')
    assert matched.status == 206 and matched_bytes == fixture["origin"][100:]
    foreign, restarted = client.fetch_range(image_path, start=100, if_range=f'"{"a" * 64}"')
    assert foreign.status == 200 and restarted == fixture["origin"]
    return {"size": size, "ranges": ["open", "suffix", "malformed-fallback", "out-of-bounds", "if-range"]}


def check_retry(base, fixture, workspace):
    """中途断连后凭残段续传，重试到完整并通过摘要对账。"""
    flaky = FlakyOpener(fail_after=4096)
    client = ResumableClient(base, attempts=5, opener=flaky)
    target_dir = workspace / "retry"
    target_dir.mkdir()
    target = target_dir / "image.sqlite"
    checksum = client.download(f"/api/cartridges/{fixture['source']}/image", target)
    assert checksum == fixture["source"]
    assert target.read_bytes() == fixture["origin"]
    assert not (target.with_name(target.name + ".resume")).exists()
    assert any(event[0] == "retry" for event in client.events)
    assert any(event[0] == "resume" for event in client.events)
    resume_call = next(call for call in flaky.calls if any("Range" in key for key in call))
    assert resume_call.get("Range") == "bytes=4096-"
    assert resume_call.get("If-range") == f'"{fixture["source"]}"'
    return {"retried": True, "events": [event[0] for event in client.events]}


def check_lane_switch(base, fixture, workspace):
    """通道在下载期间切换：同镜像余段走固定地址，通道入口要求重新开始。"""
    lane_path = f"/api/lanes/{fixture['lane']}/image"

    # 1. 从通道入口取前段，然后连接中断，留下残段与侧车。
    broken = FlakyOpener(fail_after=5000)
    partial_client = ResumableClient(base, attempts=1, opener=broken)
    partial_dir = workspace / "lane-partial"
    partial_dir.mkdir()
    target = partial_dir / "lane.sqlite"
    try:
        partial_client.download(lane_path, target)
    except Exception as exc:  # noqa: BLE001 - 预期单试后失败
        assert type(exc).__name__ == "ResumeError"
    else:
        raise AssertionError("断连注入应当导致本次下载失败。")
    prefix = target.read_bytes()
    assert 0 < len(prefix) < len(fixture["origin"])
    assert prefix == fixture["origin"][:len(prefix)]

    # 2. 期间通道切换到另一个候选。
    current = request(base, f"/api/lanes/{fixture['lane']}")["lane"]
    switched = request(base, f"/api/lanes/{fixture['lane']}/activate",
                       {"generation": current["generation"], "imprint": fixture["imprint_id"]})
    assert switched["active"] == fixture["candidate"]

    # 3. 仍在通道入口续传：If-Range 是旧镜像身份，服务端完整重下，客户端拒绝拼接。
    client = ResumableClient(base)
    try:
        client.download(lane_path, target)
    except IdentityChanged:
        pass
    else:
        raise AssertionError("通道换镜像后必须要求重新开始，不能静默拼接。")
    assert target.read_bytes() == prefix, "拒绝拼接时不得改动本地残段。"

    # 4. 明确重新开始后拿到的是新候选，且本身是有效 SQLite。
    target.unlink()
    Path(str(target) + ".resume").unlink()
    checksum = client.download(lane_path, target)
    assert checksum == fixture["candidate"]
    with image_connection(target.read_bytes()) as db:
        assert db.execute("SELECT sum(mass_mg) FROM cast_piece").fetchone() == (3840,)

    # 5. 旧版本固定地址（来源快照、封存候选）不受通道影响，可继续拿到同一镜像余段。
    fixed_dir = workspace / "fixed-origin"
    fixed_dir.mkdir()
    fixed_target = fixed_dir / "origin.sqlite"
    origin_checksum = client.download(f"/api/cartridges/{fixture['source']}/image", fixed_target)
    assert origin_checksum == fixture["source"]
    assert fixed_target.read_bytes() == fixture["origin"]

    imprint_dir = workspace / "fixed-imprint"
    imprint_dir.mkdir()
    imprint_target = imprint_dir / "candidate.sqlite"
    imprint_checksum = client.download(f"/api/imprints/{fixture['imprint_id']}/image", imprint_target)
    assert imprint_checksum == fixture["candidate"]
    assert imprint_target.read_bytes() == fixture["candidate_bytes"]
    return {"switch_guard": "restart-required", "fixed_addresses": ["cartridge", "imprint"]}


def check_identity_guard(base, fixture, workspace):
    """身份头丢失时，服务端只能完整重下，客户端仍要阻止两个镜像拼接。"""
    lane_path = f"/api/lanes/{fixture['lane']}/image"
    # 当前通道指向候选；构造一份来源残段，伪装成此前在旧指针下的中断。
    guard_dir = workspace / "guard"
    guard_dir.mkdir()
    target = guard_dir / "guard.sqlite"
    prefix = fixture["origin"][:3000]
    target.write_bytes(prefix)
    Path(str(target) + ".resume").write_text(
        json.dumps({"etag": f'"{fixture["source"]}"', "have": len(prefix)}))
    client = ResumableClient(base, opener=HeaderFilterOpener(["If-Range"]))
    try:
        client.download(lane_path, target)
    except IdentityChanged:
        pass
    else:
        raise AssertionError("身份无法核实时必须拒绝续传，不能拼出混合文件。")
    assert target.read_bytes() == prefix
    with open(target, "rb") as source:
        assert source.read(16) == b"SQLite format 3\x00"
    return {"mixed_file": "refused"}


def check_out_of_bounds_resume(base, fixture, workspace):
    """残段长度超过当前镜像时，服务端 416，客户端上报越界而不是写坏文件。"""
    odd_dir = workspace / "oversize"
    odd_dir.mkdir()
    target = odd_dir / "odd.sqlite"
    target.write_bytes(fixture["origin"][:2048])
    over = len(fixture["candidate_bytes"]) + 10
    Path(str(target) + ".resume").write_text(
        json.dumps({"etag": f'"{fixture["candidate"]}"', "have": over}))
    client = ResumableClient(base)
    try:
        client.download(f"/api/imprints/{fixture['imprint_id']}/image", target)
    except RangeUnsupported:
        pass
    else:
        raise AssertionError("超过镜像边界的残段应触发 416 并停止。")
    assert target.read_bytes() == fixture["origin"][:2048]
    return {"oversize_resume": "416"}


def main():
    with TemporaryDirectory(prefix="tenon-resume-") as tmp:
        state = Path(tmp) / "control.sqlite"
        workspace = Path(tmp) / "downloads"
        workspace.mkdir()
        with workbench(state) as base:
            fixture = build_fixture(base)
            results = {
                "ranges": check_ranges(base, fixture),
                "retry": check_retry(base, fixture, workspace),
                "lane_switch": check_lane_switch(base, fixture, workspace),
                "identity_guard": check_identity_guard(base, fixture, workspace),
                "out_of_bounds": check_out_of_bounds_resume(base, fixture, workspace),
            }
    print(json.dumps(results, ensure_ascii=False, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
