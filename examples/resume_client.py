"""独立的镜像区间续传客户端。

只用标准库 urllib，与工作台实现彼此独立，用来验证服务端的区间协议：

* 首次下载写入目标文件，并在同名 .resume 侧车保存镜像 ETag（SHA-256）与长度；
* 中断后凭侧车发 Range 续传，并用 If-Range 声明本地镜像身份；
* 服务端返回 206 时核对 ETag 与 Content-Range 起点，返回 200 时只在身份一致时
  清空重下，身份变化直接报错——绝不把两个不同镜像拼进同一个文件；
* 瞬时网络错误按预算重试；完成后用最终字节的 SHA-256 与 ETag 摘要对账。
"""

import hashlib
import json
import os
import time
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

TRANSIENT_ERRORS = (URLError, TimeoutError, ConnectionError, OSError)
SIDECAR_SUFFIX = ".resume"


class ResumeError(RuntimeError):
    """续传过程无法自动恢复。"""


class RangeUnsupported(ResumeError):
    """服务端不接受声明的区间（HTTP 416）。"""


class IdentityChanged(ResumeError):
    """续传目标的镜像身份与本地残段不一致。"""


@dataclass
class Probe:
    status: int
    etag: str
    length: int
    content_range: str | None
    accept_ranges: str | None


def parse_content_range(header):
    """解析 `bytes start-end/size`，返回 (start, end, size) 或 None。"""
    if not header or not header.startswith("bytes "):
        return None
    span, _, size_text = header[len("bytes "):].partition("/")
    start_text, _, end_text = span.partition("-")
    if not start_text.isdigit() or not end_text.isdigit() or not size_text.isdigit():
        return None
    return int(start_text), int(end_text), int(size_text)


class ResumableClient:
    def __init__(self, base, *, attempts=5, retry_delay=0.0, opener=None, timeout=8):
        self.base = base.rstrip("/")
        self.attempts = attempts
        self.retry_delay = retry_delay
        self.timeout = timeout
        self._open = opener or urlopen
        self.events = []

    # -- 单次请求 -------------------------------------------------------

    def fetch_range(self, path, start=None, suffix=None, if_range=None):
        """发起一次区间探测，返回 Probe 与完整字节，不触碰本地文件。"""
        headers = {}
        if suffix is not None:
            headers["Range"] = f"bytes=-{suffix}"
        elif start is not None:
            headers["Range"] = f"bytes={start}-"
        if if_range:
            headers["If-Range"] = if_range
        try:
            response = self._open(Request(self.base + path, headers=headers), timeout=self.timeout)
        except HTTPError as exc:
            if exc.code == 416:
                raise RangeUnsupported(f"区间越界：{exc.read()[:200]!r}") from exc
            raise
        with response:
            return Probe(
                status=response.status,
                etag=response.headers.get("ETag", ""),
                length=int(response.headers.get("Content-Length", "0")),
                content_range=response.headers.get("Content-Range"),
                accept_ranges=response.headers.get("Accept-Ranges"),
            ), response.read()

    # -- 续传下载 -------------------------------------------------------

    def download(self, path, target):
        """把 path 的镜像续传到 target，成功后返回最终 SHA-256 摘要。"""
        target = str(target)
        meta_path = target + SIDECAR_SUFFIX
        state = self._load_state(meta_path)
        last_error = None
        for _ in range(self.attempts):
            try:
                return self._attempt(path, target, meta_path, state)
            except (IdentityChanged, RangeUnsupported):
                raise
            except TRANSIENT_ERRORS as exc:
                last_error = exc
                self.events.append(("retry", type(exc).__name__))
                if self.retry_delay:
                    time.sleep(self.retry_delay)
                state = self._load_state(meta_path)
        raise ResumeError(f"重试 {self.attempts} 次后仍未完成：{last_error}") from last_error

    def _attempt(self, path, target, meta_path, state):
        headers = {}
        have = state["have"] if state else 0
        if have:
            headers["Range"] = f"bytes={have}-"
            headers["If-Range"] = state["etag"]
        try:
            response = self._open(Request(self.base + path, headers=headers), timeout=self.timeout)
        except HTTPError as exc:
            if exc.code == 416:
                raise RangeUnsupported(f"服务端拒绝越界区间，残段 {have} 字节。") from exc
            raise
        with response:
            etag = response.headers.get("ETag", "")
            if not etag:
                raise ResumeError("响应缺少 ETag，无法核对镜像身份。")
            if response.status == 206:
                if state is None:
                    raise ResumeError("无本地残段却收到 206 响应。")
                if etag != state["etag"]:
                    raise IdentityChanged("206 响应的 ETag 与本地残段不属于同一镜像。")
                parsed = parse_content_range(response.headers.get("Content-Range"))
                if parsed is None or parsed[0] != have:
                    raise ResumeError("Content-Range 起点与本地残段长度不一致。")
                self.events.append(("resume", have))
                return self._stream(response, target, meta_path, etag, state, append=True)
            if response.status != 200:
                raise ResumeError(f"意外的响应状态 {response.status}。")
            if state is not None and etag != state["etag"]:
                # 通道已指向另一个镜像：明确要求重新开始，绝不拼接。
                raise IdentityChanged("镜像身份已变化，请删除残段后重新开始下载。")
            self.events.append(("restart" if have else "start", have))
            return self._stream(response, target, meta_path, etag, state, append=False)

    def _stream(self, response, target, meta_path, etag, state, append):
        mode = "ab" if append else "wb"
        have = state["have"] if append and state else 0
        with open(target, mode) as sink:
            while True:
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                sink.write(chunk)
                have += len(chunk)
                self._write_state(meta_path, etag, have)
        return self._finalize(target, meta_path, etag)

    def _finalize(self, target, meta_path, etag):
        hasher = hashlib.sha256()
        with open(target, "rb") as source:
            while True:
                chunk = source.read(64 * 1024)
                if not chunk:
                    break
                hasher.update(chunk)
        checksum = hasher.hexdigest()
        if f'"{checksum}"' != etag:
            raise ResumeError("最终字节摘要与镜像 ETag 不一致，交付文件已保留待排查。")
        self._remove(meta_path)
        self.events.append(("verified", checksum))
        return checksum

    # -- 侧车 -----------------------------------------------------------

    @staticmethod
    def _load_state(meta_path):
        try:
            with open(meta_path, "r", encoding="utf-8") as source:
                state = json.load(source)
        except FileNotFoundError:
            return None
        if not isinstance(state, dict):
            return None
        etag, have = state.get("etag"), state.get("have")
        if not isinstance(etag, str) or not isinstance(have, int) or have < 0:
            return None
        return {"etag": etag, "have": have}

    @staticmethod
    def _write_state(meta_path, etag, have):
        temporary = meta_path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as sink:
            json.dump({"etag": etag, "have": have}, sink)
        os.replace(temporary, meta_path)

    @staticmethod
    def _remove(path):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
