"""Retry policy shared by the AWS collectors."""
from botocore.exceptions import ClientError, HTTPClientError
from botocore.exceptions import ConnectionError as BotoConnectionError
from tenacity import retry_if_exception, stop_after_attempt, wait_exponential

# Throttling and server-side faults. Anything else (access denied, validation,
# a bug in our own parsing) fails the same way on every attempt.
_TRANSIENT_CODES = frozenset({
    "Throttling",
    "ThrottlingException",
    "ThrottledException",
    "TooManyRequestsException",
    "RequestLimitExceeded",
    "LimitExceededException",
    "RequestTimeout",
    "RequestTimeoutException",
    "InternalFailure",
    "InternalError",
    "InternalServerError",
    "ServiceUnavailable",
    "ServiceUnavailableException",
})


def error_label(error: BaseException) -> str:
    """Short name of a failure for messages: the AWS error code, else the exception type."""
    if isinstance(error, ClientError):
        return error.response.get("Error", {}).get("Code", "") or "ClientError"
    return type(error).__name__


def is_transient(error: BaseException) -> bool:
    """True when another attempt can succeed: throttling, AWS faults, network."""
    if isinstance(error, ClientError):
        return error_label(error) in _TRANSIENT_CODES
    return isinstance(error, (BotoConnectionError, HTTPClientError))


RETRY = dict(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    retry=retry_if_exception(is_transient),
    reraise=True,
)
