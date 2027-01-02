"""Common error classification and retry policies for AgentERP."""

from __future__ import annotations

import http.client
import random
import time
import urllib.error
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

ERROR_CATEGORIES = (
    "AUTH",
    "PERMISSION",
    "VALIDATION",
    "NOT_FOUND",
    "RATE_LIMIT",
    "TIMEOUT",
    "TRANSPORT",
    "UNKNOWN_OUTCOME",
    "CONFLICT",
    "POLICY",
    "INTERNAL",
)

RETRYABLE_CATEGORIES = frozenset({"RATE_LIMIT", "TIMEOUT", "TRANSPORT"})


@dataclass(frozen=True)
class ErrorInfo:
    """Normalized, transport-agnostic representation of any AgentERP error."""

    code: str
    category: str
    error_type: str
    message: str
    retryable: bool
    outcome: str  # "FAILED" | "UNKNOWN"
    http_status: int | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        if self.http_status is None:
            payload.pop("http_status", None)
        return payload


def classify_error(
    error: BaseException,
    *,
    is_write: bool = False,
    http_status: int | None = None,
) -> ErrorInfo:
    """Classify an exception into a normalized ErrorInfo without leaking secrets."""
    error_type = type(error).__name__
    message = str(error).strip() or error_type

    if http_status is None and isinstance(error, urllib.error.HTTPError):
        http_status = error.code

    # Explicit HTTP status handling
    if http_status == 401:
        return ErrorInfo("AUTH_FAILED", "AUTH", error_type, message, False, "FAILED", http_status)
    if http_status == 403:
        return ErrorInfo("PERMISSION_DENIED", "PERMISSION", error_type, message, False, "FAILED", http_status)
    if http_status == 404:
        return ErrorInfo("NOT_FOUND", "NOT_FOUND", error_type, message, False, "FAILED", http_status)
    if http_status == 400:
        return ErrorInfo("VALIDATION_ERROR", "VALIDATION", error_type, message, False, "FAILED", http_status)
    if http_status == 409:
        return ErrorInfo("CONFLICT", "CONFLICT", error_type, message, False, "FAILED", http_status)
    if http_status == 429:
        return ErrorInfo(
            "RATE_LIMITED",
            "RATE_LIMIT",
            error_type,
            message,
            not is_write,
            "FAILED",
            http_status,
        )
    if http_status in {408, 504}:
        return ErrorInfo(
            "TIMEOUT",
            "TIMEOUT",
            error_type,
            message,
            not is_write,
            "UNKNOWN" if is_write else "FAILED",
            http_status,
        )
    if http_status is not None and http_status >= 500:
        return ErrorInfo(
            "UPSTREAM_ERROR",
            "TRANSPORT",
            error_type,
            message,
            not is_write,
            "UNKNOWN" if is_write else "FAILED",
            http_status,
        )

    # Match by class name/hierarchy without circular imports against Odoo client
    mro_names = {cls.__name__ for cls in type(error).__mro__}

    if "OdooAuthenticationError" in mro_names:
        return ErrorInfo("AUTH_FAILED", "AUTH", error_type, message, False, "FAILED", http_status)
    if "OdooPermissionError" in mro_names or isinstance(error, PermissionError):
        return ErrorInfo("PERMISSION_DENIED", "PERMISSION", error_type, message, False, "FAILED", http_status)
    if "OdooRecordNotFoundError" in mro_names or isinstance(error, LookupError):
        return ErrorInfo("NOT_FOUND", "NOT_FOUND", error_type, message, False, "FAILED", http_status)
    if "OdooValidationError" in mro_names or isinstance(error, ValueError):
        return ErrorInfo("VALIDATION_ERROR", "VALIDATION", error_type, message, False, "FAILED", http_status)
    if "OdooVerificationError" in mro_names:
        return ErrorInfo("VERIFICATION_MISMATCH", "UNKNOWN_OUTCOME", error_type, message, False, "UNKNOWN", http_status)
    if "OdooUnknownOutcomeError" in mro_names:
        return ErrorInfo("UNKNOWN_OUTCOME", "UNKNOWN_OUTCOME", error_type, message, False, "UNKNOWN", http_status)
    if "OdooTimeoutError" in mro_names or isinstance(error, TimeoutError) or "TimeoutException" in mro_names:
        return ErrorInfo(
            "TIMEOUT",
            "TIMEOUT",
            error_type,
            message,
            not is_write,
            "UNKNOWN" if is_write else "FAILED",
            http_status,
        )
    if "OdooRateLimitError" in mro_names:
        return ErrorInfo("RATE_LIMITED", "RATE_LIMIT", error_type, message, not is_write, "FAILED", http_status)
    if "OdooTransportError" in mro_names:
        return ErrorInfo(
            "TRANSPORT_ERROR",
            "TRANSPORT",
            error_type,
            message,
            not is_write,
            "UNKNOWN" if is_write else "FAILED",
            http_status,
        )
    if isinstance(error, ConnectionRefusedError):
        return ErrorInfo("CONNECTION_REFUSED", "TRANSPORT", error_type, message, not is_write, "FAILED", http_status)
    if isinstance(error, urllib.error.URLError):
        reason = getattr(error, "reason", error)
        if isinstance(reason, ConnectionRefusedError):
            return ErrorInfo(
                "CONNECTION_REFUSED",
                "TRANSPORT",
                error_type,
                message,
                not is_write,
                "FAILED",
                http_status,
            )
        return ErrorInfo(
            "TRANSPORT_ERROR",
            "TRANSPORT",
            error_type,
            message,
            not is_write,
            "UNKNOWN" if is_write else "FAILED",
            http_status,
        )
    if isinstance(error, (http.client.HTTPException, ConnectionError, OSError)) or "TransportError" in mro_names:
        return ErrorInfo(
            "TRANSPORT_ERROR",
            "TRANSPORT",
            error_type,
            message,
            not is_write,
            "UNKNOWN" if is_write else "FAILED",
            http_status,
        )

    return ErrorInfo("INTERNAL_ERROR", "INTERNAL", error_type, message, False, "FAILED", http_status)


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded exponential backoff retry policy — strictly disabled for writes."""

    max_attempts: int = 3
    base_delay_seconds: float = 0.25
    max_delay_seconds: float = 2.0
    jitter_seconds: float = 0.1
    retryable_categories: frozenset[str] = RETRYABLE_CATEGORIES

    def should_retry(self, info: ErrorInfo, *, attempt: int, is_write: bool) -> bool:
        if is_write:
            return False
        if attempt >= max(1, self.max_attempts):
            return False
        return info.retryable and info.category in self.retryable_categories

    def delay_for(self, attempt: int) -> float:
        exp = self.base_delay_seconds * (2 ** max(0, attempt - 1))
        capped = min(self.max_delay_seconds, exp)
        jitter = random.uniform(0.0, self.jitter_seconds) if self.jitter_seconds > 0 else 0.0
        return capped + jitter


DEFAULT_READ_RETRY = RetryPolicy(max_attempts=3, base_delay_seconds=0.25, max_delay_seconds=2.0, jitter_seconds=0.05)


def run_with_retry[T](
    operation: Callable[[], T],
    *,
    is_write: bool = False,
    policy: RetryPolicy = DEFAULT_READ_RETRY,
    sleep_fn: Callable[[float], None] = time.sleep,
    on_retry: Callable[[int, ErrorInfo, float], None] | None = None,
) -> T:
    """Execute `operation` with retries for safe reads only; writes run at most once."""
    max_attempts = 1 if is_write else max(1, policy.max_attempts)
    last_error: BaseException | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            return operation()
        except Exception as error:
            info = classify_error(error, is_write=is_write)
            if not policy.should_retry(info, attempt=attempt, is_write=is_write):
                raise
            last_error = error
            delay = policy.delay_for(attempt)
            if on_retry is not None:
                on_retry(attempt, info, delay)
            if delay > 0:
                sleep_fn(delay)
    assert last_error is not None
    raise last_error
