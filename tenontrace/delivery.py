"""镜像下载的字节投递，包括区间续传与身份判定。

所有镜像入口（来源快照、封存候选、通道当前镜像）都经过这里。
ETag 使用镜像的 SHA-256 强校验值：续传前客户端用 If-Range 声明它持有的
镜像身份，身份一致才返回余段（206），身份变化则完整重下（200），
从协议上杜绝把两个不同镜像拼成同一个文件。
"""

from .errors import DomainError
from .ranges import UNSATISFIABLE, content_range, if_range_matches, parse_range


def common_headers(identity):
    etag = f'"{identity}"'
    return etag, {
        "Content-Disposition": f'attachment; filename="tenon-{identity[:16]}.sqlite"',
        "ETag": etag,
        "Accept-Ranges": "bytes",
    }


def send_image(handler, identity, data, range_header=None, if_range=None):
    etag, headers = common_headers(identity)
    parsed = parse_range(range_header, len(data))
    if parsed is UNSATISFIABLE:
        raise DomainError(
            "range_unsatisfiable",
            "请求的字节区间超出镜像边界，请清理本地残段后重新开始。",
            status=416,
            details={"size": len(data)},
        )
    # 带 If-Range 时只有身份一致才允许区间，否则完整重下；
    # 不带 If-Range 的区间请求按 RFC 9110 直接服务。
    if parsed is not None and (if_range is None or if_range_matches(if_range, etag)):
        start, end = parsed
        chunk = data[start:end + 1]
        handler.send_bytes(
            206,
            chunk,
            "application/vnd.sqlite3",
            {**headers, "Content-Range": content_range(start, end, len(data))},
        )
        return
    # 没有 Range、Range 无法识别，或 If-Range 身份不一致：完整表示。
    handler.send_bytes(200, data, "application/vnd.sqlite3", headers)


def send_range_error(handler, exc):
    """416 仍携带当前镜像长度与 Accept-Ranges，便于客户端决定重下。"""
    size = exc.details.get("size", "*")
    handler.send_json(
        exc.status,
        {"error": exc.payload()},
        extra={"Content-Range": f"bytes */{size}", "Accept-Ranges": "bytes"},
    )
