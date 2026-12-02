"""HTTP JSON POST (stdlib only) with the retry rules from the spec.

Retry (in-call, short, a couple of times): 408, 429, 5xx, network errors.
Fail fast: 400/401/402 and every other 4xx -> PermanentError, no retry.
After the in-call retries are used up a TransientError is raised and the job
queue applies the long backoff (2, 4, 8 ... min).
"""
from __future__ import annotations

import http.client
import json
import socket
import ssl
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, Optional

from ..errors import PermanentError, TransientError

RETRYABLE_STATUS = (408, 429)


def _is_retryable(status: int) -> bool:
    return status in RETRYABLE_STATUS or 500 <= status <= 599


def _ssl_context(ca_bundle: str) -> Optional[ssl.SSLContext]:
    return ssl.create_default_context(cafile=ca_bundle) if ca_bundle else None


def _error_message(body: bytes, status: int) -> str:
    """Short, key-free message from an error body."""
    try:
        obj = json.loads(body.decode("utf-8", "replace"))
        err = obj.get("error", obj)
        if isinstance(err, dict):
            return "HTTP %d: %s" % (status, str(err.get("message") or err)[:300])
        return "HTTP %d: %s" % (status, str(err)[:300])
    except ValueError:
        return "HTTP %d: %s" % (status, body.decode("utf-8", "replace")[:200].strip())


def post_json(url: str, headers: Dict[str, str], payload: Dict[str, Any], *,
              timeout: float = 100, retries: int = 2, ca_bundle: str = "",
              sleep: Callable[[float], None] = time.sleep) -> Dict[str, Any]:
    """POST JSON, return parsed JSON. Raises TransientError / PermanentError."""
    data = json.dumps(payload).encode("utf-8")
    hdrs = {"Content-Type": "application/json", "Accept": "application/json"}
    hdrs.update(headers)
    ctx = _ssl_context(ca_bundle)
    last = "unknown error"
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers=hdrs, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                body = resp.read()
            try:
                obj = json.loads(body.decode("utf-8"))
            except ValueError:
                last = "invalid JSON in 200 response"
                obj = None
            if obj is not None:
                # OpenRouter can answer 200 with {"error": {...}} and no result
                if isinstance(obj, dict) and "error" in obj and "choices" not in obj \
                        and "text" not in obj:
                    err = obj["error"] if isinstance(obj["error"], dict) else {"message": obj["error"]}
                    code = err.get("code")
                    code = code if isinstance(code, int) else 502
                    last = _error_message(json.dumps(obj).encode(), code)
                    if not _is_retryable(code):
                        raise PermanentError(last)
                else:
                    return obj
        except urllib.error.HTTPError as e:
            last = _error_message(e.read() or b"", e.code)
            if not _is_retryable(e.code):
                raise PermanentError(last)
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError,
                http.client.HTTPException, ssl.SSLError, OSError) as e:
            reason = getattr(e, "reason", e)
            last = "network error: %s" % reason
            if isinstance(reason, ssl.SSLCertVerificationError) or \
                    "CERTIFICATE_VERIFY_FAILED" in str(reason):
                last += " (corporate TLS inspection? set CA_BUNDLE in .env)"
        if attempt < retries:
            sleep(min(30, 2 * (attempt + 1) ** 2))  # 2s, 8s, ...
    raise TransientError(last)
