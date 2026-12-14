"""Domain exceptions. They know nothing about HTTP; the API layer maps them to status codes."""


class DomainError(Exception):
    code = "domain_error"

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code:
            self.code = code


class BadRequestError(DomainError):
    code = "bad_request"


class ForbiddenError(DomainError):
    code = "forbidden"


class NotFoundError(DomainError):
    code = "not_found"


class ConflictError(DomainError):
    code = "conflict"


class RuleViolationError(DomainError):
    code = "unprocessable"


class ServiceUnavailableError(DomainError):
    code = "service_unavailable"
