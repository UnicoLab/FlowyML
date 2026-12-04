"""Recognize recoverable provider errors without requiring every cloud SDK."""

import errno
import socket
import time


MAX_PROVIDER_READ_ATTEMPTS = 4


class CachedLogReadError(RuntimeError):
    """A provider refresh failed after a previous local snapshot was available."""

    def __init__(self, error: Exception, cached_text: str):
        super().__init__(str(error) or type(error).__name__)
        self.cached_text = cached_text


_RETRYABLE_CODES = {
    # Cloud services can report throttling and timeouts with an HTTP 400 response.
    "throttling",
    "throttlingexception",
    "throttledexception",
    "slowdown",
    "toomanyrequestsexception",
    "requestlimitexceeded",
    "provisionedthroughputexceededexception",
    "requesttimeout",
    "requesttimeoutexception",
    # gRPC status names and Databricks service error codes.
    "deadline_exceeded",
    "unavailable",
    "resource_exhausted",
    "internal",
    "internal_error",
    "temporarily_unavailable",
    "too_many_requests",
}
_TRANSPORT_TYPES = {
    "ServiceRequestError",
    "ServiceResponseError",
    "EndpointConnectionError",
    "ConnectionClosedError",
    "ResponseStreamingError",
    "IncompleteReadError",
    "ConnectTimeoutError",
    "ReadTimeoutError",
    "ConnectionError",
    "ConnectError",
    "ReadError",
    "WriteError",
    "TimeoutException",
    "TransportError",
    "ProtocolError",
    "IncompleteRead",
    "ChunkedEncodingError",
}
_AUTH_TYPES = {
    "NoCredentialsError",
    "PartialCredentialsError",
    "CredentialUnavailableError",
    "ClientAuthenticationError",
    "DefaultCredentialsError",
    "Unauthenticated",
    "PermissionDenied",
    "SSLCertVerificationError",
    "SSLError",
}
_NETWORK_ERRNOS = {
    errno.ECONNABORTED,
    errno.ECONNREFUSED,
    errno.ECONNRESET,
    errno.EHOSTUNREACH,
    errno.ENETDOWN,
    errno.ENETUNREACH,
    errno.EPIPE,
    errno.ETIMEDOUT,
}


def is_retryable_provider_error(exc: BaseException) -> bool:
    """Check structured HTTP, service and transport errors, including sanitized SDK wrappers."""
    visited = set()
    while isinstance(exc, BaseException) and id(exc) not in visited:
        visited.add(id(exc))
        kinds = {base.__name__ for base in type(exc).__mro__}
        if (
            isinstance(exc, (PermissionError, FileNotFoundError, ImportError, ValueError, TypeError))
            or kinds & _AUTH_TYPES
        ):
            return False

        response = getattr(exc, "response", None)
        code = getattr(exc, "error_code", None)
        status = getattr(exc, "status_code", None) or getattr(exc, "status", None)
        if isinstance(response, dict):  # botocore ClientError
            code = (response.get("Error") or {}).get("Code") or code
            status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode") or status
        elif response is not None:
            status = getattr(response, "status_code", None) or getattr(response, "status", None) or status

        provider_code = getattr(exc, "code", None)
        if callable(provider_code):  # grpc.RpcError
            try:
                provider_code = provider_code()
            except Exception:
                provider_code = None
        if isinstance(provider_code, int):
            status = status or provider_code
        code = code or getattr(provider_code, "name", provider_code)
        if status is not None:
            try:
                http = int(status)
            except (TypeError, ValueError):
                pass
            else:
                if http in {401, 403}:
                    return False
                if http in {408, 429} or 500 <= http < 600:
                    return True
                return isinstance(code, str) and code.lower() in _RETRYABLE_CODES
        if isinstance(code, str) and code.lower() in _RETRYABLE_CODES:
            return True
        # The Databricks SDK encodes the HTTP status in the exception subclass
        # even when the response body has no error_code or response object.
        if type(exc).__module__.startswith("databricks.sdk.errors.") and kinds & {
            "TooManyRequests",
            "InternalError",
            "NotImplemented",
            "TemporarilyUnavailable",
            "DeadlineExceeded",
        }:
            return True
        if code is not None:
            return False  # An explicit service error with no transient status.

        if isinstance(exc, (TimeoutError, ConnectionError)):
            return True
        if (
            type(exc).__module__.split(".")[0]
            in {
                "azure",
                "botocore",
                "google",
                "http",
                "httpcore",
                "httpx",
                "requests",
                "urllib3",
            }
            and kinds & _TRANSPORT_TYPES
        ):
            return True
        if isinstance(exc, socket.gaierror):
            return exc.errno == socket.EAI_AGAIN
        if isinstance(exc, OSError):
            return (type(exc) is OSError and exc.errno is None) or exc.errno in _NETWORK_ERRNOS
        exc = exc.__cause__ or exc.__context__ or getattr(exc, "cause", None)
    return False


class FollowReadErrors:
    """Bound retries independently for each status or log source during a follow."""

    def __init__(self, follow: bool):
        self.follow = follow
        self.failures = {}

    def failed(self, channel, error, *, retryable=None):
        if retryable is None:
            retryable = is_retryable_provider_error(error)
        count = self.failures.get(channel, 0) + 1
        if not self.follow or not retryable or count >= MAX_PROVIDER_READ_ATTEMPTS:
            raise error
        self.failures[channel] = count

    def succeeded(self, channel):
        self.failures.pop(channel, None)


def open_log_client(factory, interval):
    """Allow a transient SDK client initialization failure during a live follow."""
    errors = FollowReadErrors(follow=interval is not None)
    while True:
        try:
            return factory()
        except Exception as exc:
            errors.failed("client", exc)
            time.sleep(interval)
