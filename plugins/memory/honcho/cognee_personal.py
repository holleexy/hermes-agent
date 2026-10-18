"""Thin stdlib client for Cognee-backed personal memory."""

from __future__ import annotations

import json
import hashlib
import fcntl
import os
import pathlib
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

_REPLAY_LOCK = threading.Lock()


def _url() -> str:
    url = os.environ.get("COGNEE_SERVICE_URL", "http://127.0.0.1:18000").rstrip("/")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("remote Cognee endpoints require HTTPS")
    return url


def _dataset() -> str:
    return os.environ.get("COGNEE_PERSONAL_DATASET", "hermes-personal")


def cutover_active() -> bool:
    if os.environ.get("HONCHO_COGNEE_CUTOVER") != "1":
        return False
    marker_path = os.environ.get(
        "HONCHO_COGNEE_CUTOVER_MARKER",
        os.path.expanduser("~/.local/state/hermes/company-brain/honcho-cognee-personal/cutover.json"),
    )
    try:
        with open(marker_path, encoding="utf-8") as handle:
            marker = json.load(handle)
    except (OSError, ValueError):
        return False
    return marker.get("active") is True and marker.get("dataset") == _dataset()


def _post(path: str, payload: dict[str, Any], timeout: int = 30) -> Any:
    request = urllib.request.Request(
        f"{_url()}{path}",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read()
    return json.loads(body) if body else None


def search(query: str, limit: int = 10) -> list[str]:
    # Fail-soft when Cognee is stopped (Owner physical decommission; Honcho remains).
    try:
        result = _post(
            "/api/v1/search",
            {
                "searchType": "GRAPH_COMPLETION",
                "datasets": [_dataset()],
                "query": query,
                "topK": limit,
                "onlyContext": True,
                "includeReferences": True,
            },
        )
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return []
    if not isinstance(result, list):
        return []
    return [str(item.get("search_result") or item.get("text") or item) for item in result]


def _queue_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get(
        "HONCHO_COGNEE_QUEUE_DIR",
        os.path.expanduser("~/.local/state/hermes/company-brain/honcho-cognee-personal/write-queue"),
    ))


def _record(content: str, kind: str, peer: str, source_id: str = "") -> dict[str, str]:
    payload = {"kind": kind, "peer": peer, "content": content, "source_id": source_id}
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {**payload, "idempotency_key": hashlib.sha256(canonical.encode()).hexdigest()}


def _path(directory: str, key: str) -> pathlib.Path:
    return _queue_dir() / directory / f"{key}.json"


def _persist(record: dict[str, str]) -> pathlib.Path:
    path = _path("pending", record["idempotency_key"])
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or _path("delivered", record["idempotency_key"]).exists():
        return path
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        json.dump(record, handle, ensure_ascii=False, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
        temporary = pathlib.Path(handle.name)
    try:
        os.link(temporary, path)
    except FileExistsError:
        pass
    finally:
        temporary.unlink(missing_ok=True)
    return path


def _send(record: dict[str, str]) -> None:
    body_record = json.dumps(record, ensure_ascii=False, sort_keys=True).encode("utf-8")
    boundary = b"hermes-cognee-personal"
    fields = (("datasetName", _dataset()), ("node_set", "personal-memory"))
    body = b"".join(
        b"--" + boundary + b"\r\n" + f'Content-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        for name, value in fields
    )
    body += (
        b"--" + boundary + b'\r\nContent-Disposition: form-data; name="data"; filename="personal.json"\r\n'
        + b"Content-Type: application/json\r\n\r\n" + body_record + b"\r\n--" + boundary + b"--\r\n"
    )
    request = urllib.request.Request(
        f"{_url()}/api/v1/remember",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary.decode()}"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=300) as response:
        response.read()


def _deliver(path: pathlib.Path, record: dict[str, str]) -> None:
    try:
        delays = [float(item) for item in os.environ.get("HONCHO_COGNEE_RETRY_DELAYS", "0.25,1").split(",") if item]
    except ValueError:
        delays = [0.25, 1]
    for delay in [0.0, *delays]:
        if delay:
            time.sleep(delay)
        try:
            _send(record)
            delivered = _path("delivered", record["idempotency_key"])
            delivered.parent.mkdir(parents=True, exist_ok=True)
            os.replace(path, delivered)
            return
        except urllib.error.HTTPError as error:
            if 400 <= error.code < 500:
                rejected = _path("dlq", record["idempotency_key"])
                rejected.parent.mkdir(parents=True, exist_ok=True)
                os.replace(path, rejected)
                return
        except (OSError, urllib.error.URLError):
            pass


def remember(content: str, *, kind: str, peer: str, source_id: str = "") -> str:
    record = _record(content, kind, peer, source_id)
    key = record["idempotency_key"]
    if _path("delivered", key).exists():
        return key
    _persist(record)
    replay_pending()
    return key


def replay_pending() -> dict[str, int]:
    result = {"written": 0, "failed": 0}
    lock_path = _queue_dir() / "replay.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with _REPLAY_LOCK, lock_path.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for path in sorted((_queue_dir() / "pending").glob("*.json")):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                _deliver(path, record)
                result["written" if not path.exists() else "failed"] += 1
            except (ValueError, KeyError, TypeError):
                rejected = _queue_dir() / "dlq" / path.name
                rejected.parent.mkdir(parents=True, exist_ok=True)
                os.replace(path, rejected)
                result["failed"] += 1
            except OSError:
                result["failed"] += 1
    return result
