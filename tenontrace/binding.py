import re

from .errors import DomainError

HEADER = "X-Tenon-Source"
DIGEST = re.compile(r"[0-9a-f]{64}")


def confirm(headers, expected):
    """Require a write that names a source identity to match the record it touches.

    The browser always sends its pinned digest. If that digest disagrees with the
    identity the write would actually bind to, the request is refused rather than
    landing on the wrong side of a two-tab review/draft split.
    """
    declared = headers.get(HEADER)
    if declared is None:
        return None
    if not DIGEST.fullmatch(declared):
        raise DomainError("source_binding", "写的来源身份须为 SHA-256 摘要。", status=409)
    if declared != expected:
        raise DomainError("source_binding", "写操作声明的来源与目标绑定身份不一致。", status=409,
                          details={"declared": declared, "bound": expected})
    return declared
