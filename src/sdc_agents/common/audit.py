"""JSONL audit logger for SDC Agent tool invocations.

Every tool call is logged with agent, tool, sanitized inputs/outputs,
timestamp, and duration; a call that raises is logged too, with
``status: "error"`` and the exception class (see :func:`audited`).
Sensitive values are redacted automatically: by key name, and inside
string values that carry credentials (a URL with a password, an
``Authorization`` value, a Telegram bot path, a Slack webhook path).

The file is opened for append only and created with mode 0600. That is not
tamper evidence: anyone who can write as the same OS user can rewrite it.
"""

from __future__ import annotations

import functools
import inspect
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Literal

_SENSITIVE_KEY_FRAGMENTS = {
    "connection",
    "token",
    "key",
    "password",
    "passwd",
    "pwd",
    "secret",
    "auth",  # auth, authorization, oauth
    "credential",
    "dsn",
    "webhook",
    "cookie",
}

REDACTED = "***REDACTED***"

# Keys the logger itself writes when it summarizes a value.
_SUMMARY_MARKERS = {"_type", "_keys", "_count", "_length"}

# Credentials inside string values.
_VALUE_PATTERNS = [
    # scheme://user:password@host -> scheme://***REDACTED***@host
    (re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)[^/\s:@]*:[^/\s@]*@"), r"\1" + REDACTED + "@"),
    # Telegram bot API path: /bot<id>:<token>/
    (re.compile(r"(?i)(/bot)[0-9]+:[A-Za-z0-9_\-]+"), r"\1" + REDACTED),
    # Slack incoming webhook path
    (re.compile(r"(?i)(hooks\.slack\.com/services/)[^\s'\"]+"), r"\1" + REDACTED),
    # Authorization header values: the scheme as written, then a credential
    # with at least one digit (so prose such as "Token validation" is left alone)
    (
        re.compile(r"\b(Bearer|Token|Basic) (?=[A-Za-z0-9._~+/=\-]*\d)[A-Za-z0-9._~+/=\-]{12,}"),
        r"\1 " + REDACTED,
    ),
]

# Output keys whose scalar values survive the ``standard`` summary, so the
# compliance report can count outcomes without verbose logging.
_OUTCOME_KEYS = {
    "status",
    "valid",
    "settled",
    "recovered",
    "recovered_valid",
    "count",
    "failed",
    "error_type",
    "error",
    "exceptional_values_count",
    "conformance_status",
}
# Fields of each ExceptionalValue entry kept at ``standard`` level. Reasons
# can quote the source value, so they are logged at ``verbose`` level only.
_EV_KEYS = ("path", "code", "name", "inserted")
_MAX_OUTCOME_STR = 500


def redact_text(text: str, secrets: tuple[str, ...] = ()) -> str:
    """``text`` with known credential shapes, and each of ``secrets``, replaced."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, REDACTED)
    for pattern, repl in _VALUE_PATTERNS:
        text = pattern.sub(repl, text)
    return text


def safe_error(exc: BaseException) -> str:
    """A description of ``exc`` that carries no URL and no secret.

    HTTP errors are reduced to their status code; transport errors to their
    class. Anything else keeps its message, with credentials redacted.
    """
    try:
        import httpx
    except ImportError:  # pragma: no cover - httpx is a dependency
        httpx = None
    if httpx is not None:
        if isinstance(exc, httpx.HTTPStatusError):
            return f"HTTP {exc.response.status_code}"
        if isinstance(exc, httpx.HTTPError):
            return type(exc).__name__
    message = redact_text(str(exc))
    if len(message) > _MAX_OUTCOME_STR:
        message = message[:_MAX_OUTCOME_STR] + "..."
    return f"{type(exc).__name__}: {message}" if message else type(exc).__name__


class AuditLogger:
    """Audit logger writing JSONL records, appended to one file."""

    def __init__(self, path: str | Path, log_level: Literal["standard", "verbose"] = "standard"):
        self._path = Path(path)
        self._log_level = log_level
        self._path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def path(self) -> Path:
        return self._path

    def log(
        self,
        *,
        agent: str,
        tool: str,
        inputs: Dict[str, Any],
        outputs: Any,
        start_time: float,
    ) -> None:
        """Write a single audit record.

        Args:
            agent: Name of the agent that invoked the tool.
            tool: Name of the tool function.
            inputs: Tool input arguments (will be sanitized).
            outputs: Tool return value (will be sanitized/summarized).
            start_time: ``time.monotonic()`` value captured before tool execution.
        """
        duration_ms = round((time.monotonic() - start_time) * 1000, 2)
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "agent": agent,
            "tool": tool,
            "inputs": self._sanitize(inputs),
            "outputs": self._process_outputs(outputs),
            "duration_ms": duration_ms,
        }
        line = json.dumps(record, default=str) + "\n"
        fd = os.open(self._path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a") as f:
            f.write(line)

    def log_failure(
        self,
        *,
        agent: str,
        tool: str,
        inputs: Dict[str, Any],
        exc: BaseException,
        start_time: float,
    ) -> None:
        """Write the record for a tool call that raised.

        Inputs are reduced to their shape (scalars kept, containers counted),
        whatever the log level: a refused call's arguments may be the very
        data the refusal kept out.
        """
        self.log(
            agent=agent,
            tool=tool,
            inputs={k: _input_shape(v) for k, v in inputs.items()},
            outputs={
                "status": "error",
                "error_type": type(exc).__name__,
                "error": safe_error(exc),
            },
            start_time=start_time,
        )

    def _sanitize(self, obj: Any) -> Any:
        """Redact values for sensitive keys, and credentials inside strings."""
        if isinstance(obj, dict):
            return {
                k: REDACTED if self._is_sensitive_key(k) else self._sanitize(v)
                for k, v in obj.items()
            }
        if isinstance(obj, (list, tuple, set, frozenset)):
            return [self._sanitize(item) for item in obj]
        if isinstance(obj, str):
            return redact_text(obj)
        return obj

    def _is_sensitive_key(self, key: Any) -> bool:
        """Check if a key name contains any sensitive fragment."""
        if key in _SUMMARY_MARKERS:
            return False
        lower = str(key).lower()
        return any(frag in lower for frag in _SENSITIVE_KEY_FRAGMENTS)

    def _process_outputs(self, outputs: Any) -> Any:
        """Sanitize and optionally summarize outputs based on log level."""
        sanitized = self._sanitize(outputs)
        if self._log_level == "verbose":
            return sanitized
        return self._summarize(sanitized)

    def _summarize(self, obj: Any) -> Any:
        """Reduce outputs to counts for standard log level.

        Outcome scalars (``status``, ``valid``, ``failed``, ...) and the
        location and code of each ExceptionalValue are kept beside the keys.
        """
        if isinstance(obj, list):
            return {"_type": "list", "_count": len(obj)}
        if isinstance(obj, dict):
            summary: dict = {"_type": "dict", "_keys": list(obj.keys())}
            for k in _OUTCOME_KEYS:
                v = obj.get(k)
                if isinstance(v, (bool, int, float)) or (
                    isinstance(v, str) and len(v) <= _MAX_OUTCOME_STR
                ):
                    summary[k] = v
            evs = obj.get("exceptional_values")
            if isinstance(evs, list):
                summary["exceptional_values"] = [
                    {f: ev.get(f) for f in _EV_KEYS if f in ev}
                    for ev in evs
                    if isinstance(ev, dict)
                ]
            return summary
        if isinstance(obj, str) and len(obj) > 200:
            return {"_type": "str", "_length": len(obj)}
        return obj


def _input_shape(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= 200 else {"_type": "str", "_length": len(value)}
    if isinstance(value, dict):
        return {"_type": "dict", "_keys": [str(k) for k in value.keys()]}
    if isinstance(value, (list, tuple, set)):
        return {"_type": "list", "_count": len(value)}
    return {"_type": type(value).__name__}


def audited(agent: str):
    """Decorate an async tool method so a call that raises is logged, then re-raised.

    The toolset must have an ``_audit`` AuditLogger. Successful calls keep
    logging themselves as before.
    """

    def decorator(fn):
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        async def wrapper(self, *args, **kwargs):
            start = time.monotonic()
            try:
                return await fn(self, *args, **kwargs)
            except Exception as exc:
                audit = getattr(self, "_audit", None)
                if audit is not None:
                    try:
                        bound = sig.bind_partial(self, *args, **kwargs)
                        inputs = {k: v for k, v in bound.arguments.items() if k != "self"}
                    except TypeError:
                        inputs = {"_args": len(args), "_kwargs": sorted(kwargs)}
                    audit.log_failure(
                        agent=agent, tool=fn.__name__, inputs=inputs, exc=exc, start_time=start
                    )
                raise

        return wrapper

    return decorator
