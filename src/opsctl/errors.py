from typing import Any


class FactoryError(Exception):
    def __init__(self, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable

    def result(self) -> dict[str, Any]:
        return {
            "schema_version": "1",
            "status": "ERROR",
            "summary": str(self),
            "error": {"code": self.code, "retryable": self.retryable},
        }

