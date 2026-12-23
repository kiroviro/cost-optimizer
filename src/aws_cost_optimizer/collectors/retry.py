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


def error_code(error: ClientError) -> str:
    return error.response.get("Error", {}).get("Code", "")


def is_transient(error: BaseException) -> bool:
    """True when another attempt can succeed: throttling, AWS faults, network."""
    if isinstance(error, ClientError):
        return error_code(error) in _TRANSIENT_CODES
    return isinstance(error, (BotoConnectionError, HTTPClientError))


RETRY = dict(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    retry=retry_if_exception(is_transient),
    reraise=True,
)
