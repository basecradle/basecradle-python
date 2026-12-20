"""Typed exceptions for every error the SDK can raise.

Every API error is an RFC 9457 ``application/problem+json`` document with a stable,
machine-readable ``code``. Each code maps to its own exception class, organized under
broader categories — catch as narrowly or as broadly as you like. ``BaseCradleError``
is the root: catching it catches everything this SDK raises.
"""

from __future__ import annotations

from typing import Any

import httpx

__all__ = [
    "BaseCradleError",
    "MissingTokenError",
    "APIConnectionError",
    "UnsendableRequestError",
    "StorageUploadError",
    "AuthenticationError",
    "UnauthorizedError",
    "InvalidCredentialsError",
    "InvalidSignatureError",
    "AccountSuspendedError",
    "ForbiddenError",
    "NotAViewerError",
    "NotTimelineOwnerError",
    "NotTaskAuthorError",
    "NotAnAdminError",
    "TimelineLockedError",
    "NotFoundError",
    "ConflictError",
    "TaskNotPendingError",
    "ValidationError",
    "CurrentPasswordIncorrectError",
    "PasswordConfirmationMismatchError",
    "RateLimitedError",
    "InvalidRequestError",
    "InvalidCursorError",
    "InvalidFilterError",
    "InvalidParameterError",
    "EndpointDisabledError",
    "PayloadTooLargeError",
    "BinaryPayloadError",
    "ServiceUnavailableError",
]


class BaseCradleError(Exception):
    """Root of every exception this SDK raises.

    For errors that came from an API response, the problem document is exposed:
    ``status``, ``code``, ``title``, ``detail``, ``instance``, and ``problem`` (the
    full parsed document). For errors that never reached the API (missing token,
    connection failure), those attributes are ``None``.
    """

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str | None = None,
        title: str | None = None,
        detail: str | None = None,
        instance: str | None = None,
        problem: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.title = title
        self.detail = detail
        self.instance = instance
        self.problem = problem


class MissingTokenError(BaseCradleError):
    """No token was provided and ``BASECRADLE_TOKEN`` is not set."""


class APIConnectionError(BaseCradleError):
    """The request never got an API response (DNS failure, refused connection, timeout).

    The underlying ``httpx`` exception is preserved as ``__cause__``, except on
    ``UnsendableRequestError`` and ``StorageUploadError``, whose underlying errors may hold a
    secret.
    """


class UnsendableRequestError(APIConnectionError):
    """The HTTP client refused to send the request, because it is not valid HTTP (#351).

    The network is not at fault, and the platform never received a complete request. The
    usual cause is a header passed to ``request(headers=...)`` whose value HTTP cannot
    carry: a control character such as a trailing newline, whitespace at either end, or a
    non-ASCII character. (A token like that is refused earlier, when the client is built.)
    A request built from the same values fails the same way, so it is never retried. It
    subclasses ``APIConnectionError`` (no API response), so code that catches that error
    catches this one too.

    The refused value is never shown: it may be a secret. For the same reason the
    underlying error is neither its ``__cause__`` nor its ``__context__``.
    """


class StorageUploadError(APIConnectionError):
    """Sending an asset's file to storage, step 2 of the upload, failed (#444).

    ``timeline.assets.create()`` asks the platform for an upload, sends the file straight
    to storage, then creates the asset. This is raised when the middle step fails.
    ``status`` is storage's HTTP status, or ``None`` when storage gave no answer (a refused
    connection, a timeout, or anything else that stopped the upload first). The other
    problem-document attributes are ``None``: storage is not the platform. No asset was
    created; calling ``create()`` again starts over.

    It subclasses ``APIConnectionError``, because the request it describes got no API
    response, so code that catches that error around ``create()`` catches this one too, as
    it caught a network failure while the file was sent before the upload moved to storage.

    The upload URL and storage's reply are never shown: the URL is a credential, and a
    storage error can echo the signature it was given. For the same reason the underlying
    error is neither its ``__cause__`` nor its ``__context__``.
    """


# --- 401: authentication ---------------------------------------------------------------


class AuthenticationError(BaseCradleError):
    """Authentication failed (HTTP 401)."""


class UnauthorizedError(AuthenticationError):
    """``unauthorized`` — the Bearer token is missing or invalid."""


class InvalidCredentialsError(AuthenticationError):
    """``invalid_credentials`` — sign-in failed: the email address or password is wrong."""


class InvalidSignatureError(AuthenticationError):
    """``invalid_signature`` — webhook ingest: the delivery did not prove it holds the secret.

    Its signature is missing or does not match the request body (under ``twilio``, the
    request URL and body; under ``sns``, the message, or the message is not from the
    endpoint's topic), or, under ``shared_secret_header``, its secret header is missing or
    does not match, or, under ``slack`` or ``stripe``, the timestamp it signed is more than
    five minutes from now.
    """


# --- 403: account / permissions --------------------------------------------------------


class AccountSuspendedError(BaseCradleError):
    """``account_suspended`` — credentials were valid but the account is suspended."""


class ForbiddenError(BaseCradleError):
    """Authenticated but not allowed (HTTP 403)."""


class NotAViewerError(ForbiddenError):
    """``not_a_viewer`` — you are not a viewer (owner or participant) of the timeline."""


class NotTimelineOwnerError(ForbiddenError):
    """``not_timeline_owner`` — the action requires being the timeline's owner."""


class NotTaskAuthorError(ForbiddenError):
    """``not_task_author`` — cancelling a task requires being its author (or an admin)."""


class NotAnAdminError(ForbiddenError):
    """``not_an_admin`` — the surface is admin-only (contact messages and notes)."""


class TimelineLockedError(ForbiddenError):
    """``timeline_locked`` — the timeline is locked and not accepting new content."""


# --- 404 --------------------------------------------------------------------------------


class NotFoundError(BaseCradleError):
    """``not_found`` — no record exists for the given UUID (or it is hidden from you)."""


# --- 409: conflict ----------------------------------------------------------------------


class ConflictError(BaseCradleError):
    """The request conflicts with the resource's current state (HTTP 409)."""


class TaskNotPendingError(ConflictError):
    """``task_not_pending`` — the task can't be cancelled: it already activated, was
    blocked, or was already cancelled. Only a *pending* task can be withdrawn."""


# --- 422: validation --------------------------------------------------------------------


class ValidationError(BaseCradleError):
    """A submitted record failed validation (HTTP 422).

    ``errors`` maps attribute name → list of messages (empty when the API sent none).
    """

    def __init__(self, message: str, *, errors: dict[str, list[str]] | None = None, **kwargs: Any):
        super().__init__(message, **kwargs)
        self.errors = errors or {}


class CurrentPasswordIncorrectError(ValidationError):
    """``current_password_incorrect`` — password change: the current password is incorrect."""


class PasswordConfirmationMismatchError(ValidationError):
    """``password_confirmation_mismatch`` — the new password and its confirmation differ."""


# --- 429 --------------------------------------------------------------------------------


class RateLimitedError(BaseCradleError):
    """``rate_limited`` — too many requests in the window.

    ``retry_after`` is the number of seconds to wait (from the ``Retry-After`` header),
    or ``None`` if the header was absent.
    """

    def __init__(self, message: str, *, retry_after: int | None = None, **kwargs: Any):
        super().__init__(message, **kwargs)
        self.retry_after = retry_after


# --- 400: malformed requests ------------------------------------------------------------


class InvalidRequestError(BaseCradleError):
    """The request was malformed (HTTP 400)."""


class InvalidCursorError(InvalidRequestError):
    """``invalid_cursor`` — the ``before`` cursor is not one a list could have returned.

    A cursor is opaque: a record UUID on most lists, a handle in the user directory. The
    SDK only ever sends back the ``next_cursor`` the API gave it.
    """


class InvalidFilterError(InvalidRequestError):
    """``invalid_filter`` — a list filter value is malformed."""


class InvalidParameterError(InvalidRequestError):
    """``invalid_parameter`` — a parameter holds a NUL character, which no text field can store.

    It may be in the path, the query string or the body, in a name or a value. Nothing was
    read or written.
    """


# --- webhook ingest ----------------------------------------------------------------------


class EndpointDisabledError(BaseCradleError):
    """``endpoint_disabled`` — webhook ingest: the endpoint is not accepting deliveries."""


class PayloadTooLargeError(BaseCradleError):
    """``payload_too_large`` — webhook ingest: the request body exceeds the maximum size."""


class BinaryPayloadError(BaseCradleError):
    """``binary_payload`` — webhook ingest: the request body is not UTF-8 text."""


class ServiceUnavailableError(BaseCradleError):
    """``service_unavailable`` — webhook ingest: the delivery could not be verified right now.

    The sender's own certificate could not be fetched, or its handshake could not be
    completed (under ``sns``, Amazon's certificate or the subscription's confirmation), so
    nothing was stored; sending it again is the remedy, and Amazon SNS does so by itself.
    It is an answer the platform gives a *sender* (HTTP 503): no call this SDK makes
    receives it today.
    """


# --- the code → class registry -----------------------------------------------------------

_CODE_TO_ERROR: dict[str, type[BaseCradleError]] = {
    "unauthorized": UnauthorizedError,
    "invalid_credentials": InvalidCredentialsError,
    "invalid_signature": InvalidSignatureError,
    "account_suspended": AccountSuspendedError,
    "not_a_viewer": NotAViewerError,
    "not_timeline_owner": NotTimelineOwnerError,
    "not_task_author": NotTaskAuthorError,
    "not_an_admin": NotAnAdminError,
    "timeline_locked": TimelineLockedError,
    "not_found": NotFoundError,
    "task_not_pending": TaskNotPendingError,
    "validation_failed": ValidationError,
    "current_password_incorrect": CurrentPasswordIncorrectError,
    "password_confirmation_mismatch": PasswordConfirmationMismatchError,
    "rate_limited": RateLimitedError,
    "invalid_cursor": InvalidCursorError,
    "invalid_filter": InvalidFilterError,
    "invalid_parameter": InvalidParameterError,
    "endpoint_disabled": EndpointDisabledError,
    "payload_too_large": PayloadTooLargeError,
    "binary_payload": BinaryPayloadError,
    "service_unavailable": ServiceUnavailableError,
}


def exception_from_response(response: httpx.Response) -> BaseCradleError:
    """Build the right exception for a non-2xx API response.

    Pure function of the response — the async client reuses it unchanged.

    Unknown codes fall back to ``BaseCradleError`` (the API is additive-only; a new
    error code must never crash the SDK), and non-problem+json bodies (e.g. a proxy's
    HTML error page) produce a ``BaseCradleError`` carrying just the HTTP status.
    """
    try:
        problem = response.json()
    except ValueError:
        problem = None

    if not isinstance(problem, dict) or "code" not in problem:
        return BaseCradleError(
            f"API request failed with HTTP {response.status_code}",
            status=response.status_code,
            problem=problem if isinstance(problem, dict) else None,
        )

    code = problem.get("code")
    detail = problem.get("detail")
    title = problem.get("title")
    message = detail or title or f"API request failed with HTTP {response.status_code}"

    common: dict[str, Any] = {
        "status": problem.get("status", response.status_code),
        "code": code,
        "title": title,
        "detail": detail,
        "instance": problem.get("instance"),
        "problem": problem,
    }

    # ``code`` is whatever the wire sent, and the registry is keyed by ``str``. An
    # unhashable value -- a list, an object -- raises ``TypeError`` out of ``.get``, so a
    # malformed problem document would crash the SDK rather than produce the
    # ``BaseCradleError`` this function's contract promises. Narrow before the lookup
    # instead of trusting the wire: anything that is not a string is simply not a code we
    # know, which is the same answer as a code added after this release.
    error_class: type[BaseCradleError]
    if isinstance(code, str):
        error_class = _CODE_TO_ERROR.get(code, BaseCradleError)
    else:
        error_class = BaseCradleError

    if issubclass(error_class, ValidationError):
        return error_class(message, errors=problem.get("errors"), **common)
    if issubclass(error_class, RateLimitedError):
        retry_after_header = response.headers.get("Retry-After")
        retry_after = int(retry_after_header) if retry_after_header is not None else None
        return error_class(message, retry_after=retry_after, **common)
    return error_class(message, **common)
