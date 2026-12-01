"""HTTP 字节区间解析（RFC 9110 第 14 章）。

镜像以 SHA-256 摘要作为强 ETag，区间请求只服务单个 bytes 区间。
无法解析或多区间的 Range 头按规范忽略，由调用方回退为完整 200 响应；
可解析但超出文件边界的区间返回 UNSATISFIABLE，由调用方回答 416。
"""

# 可解析但没有可返回字节，例如 bytes=100- 而文件只有 50 字节。
UNSATISFIABLE = object()


def parse_range(header, size):
    """把 Range 头解析为闭区间 (start, end)。

    返回 None 表示该 Range 头应被忽略并回退完整下载；
    返回 UNSATISFIABLE 表示区间明确越界，应回答 416。
    """
    if not header:
        return None
    header = header.strip()
    if not header.startswith("bytes="):
        return None
    spec = header[len("bytes="):].strip()
    if not spec or "," in spec:
        # 工作台只支持单个区间，多区间请求回退为完整表示。
        return None
    if spec.startswith("-"):
        suffix = spec[1:].strip()
        if not suffix.isascii() or not suffix.isdigit():
            return None
        length = int(suffix)
        if length <= 0:
            return UNSATISFIABLE
        start = max(0, size - length)
        return start, size - 1
    if "-" not in spec:
        return None
    start_text, end_text = spec.split("-", 1)
    start_text, end_text = start_text.strip(), end_text.strip()
    if not start_text.isascii() or not start_text.isdigit():
        return None
    start = int(start_text)
    if start >= size:
        return UNSATISFIABLE
    if end_text == "":
        return start, size - 1
    if not end_text.isascii() or not end_text.isdigit():
        return None
    end = int(end_text)
    if end < start:
        return None
    return start, min(end, size - 1)


def if_range_matches(value, etag):
    """If-Range 只接受与当前镜像一致的强 ETag；日期或其他写法触发完整重下。"""
    if not value:
        return False
    candidate = value.strip()
    return bool(candidate) and not candidate.startswith("W/") and candidate == etag


def content_range(start, end, size):
    return f"bytes {start}-{end}/{size}"
