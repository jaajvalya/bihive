"""Application errors, returned to clients as RFC 9457 problem details."""


class AppError(Exception):
    status = 400
    code = "bad_request"
    title = "The request could not be completed"

    def __init__(self, detail: str = "", **extra):
        super().__init__(detail or self.title)
        self.detail = detail or self.title
        self.extra = extra


class Invalid(AppError):
    status, code, title = 422, "invalid", "Some values need attention"


class NotSignedIn(AppError):
    status, code, title = 401, "not_signed_in", "Sign in to continue"


class Forbidden(AppError):
    status, code, title = 403, "forbidden", "Your role does not allow this action"


class NoDataAccess(AppError):
    status, code = 403, "no_data_access"
    title = "You do not have access to this data. Ask the owner or your administrator."


class NotFound(AppError):
    status, code, title = 404, "not_found", "This item does not exist or you cannot see it"


class Conflict(AppError):
    status, code, title = 409, "conflict", "This action conflicts with the current state"


class VersionMismatch(AppError):
    status, code = 412, "version_mismatch"
    title = "Someone else changed this item. Reload it and try again."


class TooManyRequests(AppError):
    status, code, title = 429, "rate_limited", "Too many requests. Wait a minute and try again."


class PlanError(AppError):
    """A query plan that names something unknown, unapproved or incompatible."""

    status, code, title = 422, "invalid_plan", "This combination cannot be queried"


class SourceUnavailable(AppError):
    status, code, title = 503, "source_unavailable", "This source is not responding."


class QueryTimeout(AppError):
    status, code = 504, "query_timeout"
    title = "This took too long. Add a filter or choose a shorter period."


class AiUnavailable(AppError):
    status, code = 503, "ai_unavailable"
    title = "AI features are not available now. You can still build and view reports."
