class DomainError(Exception):
    def __init__(self, code, message, *, status=400, details=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.details = details or {}

    def payload(self):
        return {"code": self.code, "message": str(self), "details": self.details}


def require(condition, code, message, **details):
    if not condition:
        raise DomainError(code, message, details=details)
