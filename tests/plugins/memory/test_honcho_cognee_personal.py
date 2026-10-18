import json
import threading
import urllib.error

import pytest

from plugins.memory.honcho import HonchoMemoryProvider, cognee_personal


@pytest.fixture(autouse=True)
def isolated_queue(monkeypatch, tmp_path):
    monkeypatch.setenv("HONCHO_COGNEE_QUEUE_DIR", str(tmp_path / "queue"))


def test_search_is_scoped_to_personal_dataset(monkeypatch):
    sent = {}
    monkeypatch.setenv("COGNEE_PERSONAL_DATASET", "personal-test")
    monkeypatch.setattr(cognee_personal, "_post", lambda _path, payload, timeout=30: sent.update(payload) or [{"search_result": "fact"}])

    assert cognee_personal.search("preference") == ["fact"]
    assert sent["datasets"] == ["personal-test"]


def test_search_fails_soft_when_cognee_is_unavailable(monkeypatch):
    def unavailable(*_args, **_kwargs):
        raise urllib.error.URLError("Cognee physically decommissioned")

    monkeypatch.setattr(cognee_personal, "_post", unavailable)

    assert cognee_personal.search("preference") == []


def test_remote_cognee_requires_tls(monkeypatch):
    monkeypatch.setenv("COGNEE_SERVICE_URL", "http://cognee.example")
    with pytest.raises(ValueError, match="HTTPS"):
        cognee_personal._url()


def test_remember_uses_native_endpoint_and_personal_node_set(monkeypatch):
    captured = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return b"{}"

    def fake_open(request, timeout):
        captured["url"] = request.full_url
        captured["body"] = request.data
        return Response()

    monkeypatch.setattr(cognee_personal.urllib.request, "urlopen", fake_open)
    cognee_personal.remember("concise", kind="conclusion", peer="user")

    assert captured["url"].endswith("/api/v1/remember")
    assert b"personal-memory" in captured["body"]
    assert json.loads(captured["body"].split(b"Content-Type: application/json\r\n\r\n", 1)[1].split(b"\r\n--", 1)[0])["content"] == "concise"


def test_stable_key_distinguishes_repeated_content_by_source_id(monkeypatch):
    monkeypatch.setattr(cognee_personal, "_send", lambda _record: None)
    first = cognee_personal.remember("same", kind="message", peer="user", source_id="s:1")
    second = cognee_personal.remember("same", kind="message", peer="user", source_id="s:2")
    assert first != second


def test_remember_failure_is_durable_and_replayed_once(monkeypatch, tmp_path):
    attempts = 0

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return b"{}"

    def flaky_open(_request, timeout):
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            raise urllib.error.URLError("temporary outage")
        return Response()

    monkeypatch.setenv("HONCHO_COGNEE_QUEUE_DIR", str(tmp_path))
    monkeypatch.setenv("HONCHO_COGNEE_RETRY_DELAYS", "0")
    monkeypatch.setattr(cognee_personal.urllib.request, "urlopen", flaky_open)

    key = cognee_personal.remember("concise", kind="conclusion", peer="user")
    pending = list(tmp_path.glob("pending/*.json"))
    assert len(pending) == 1
    assert json.loads(pending[0].read_text())["idempotency_key"] == key

    assert cognee_personal.replay_pending() == {"written": 1, "failed": 0}
    assert not list(tmp_path.glob("pending/*.json"))
    assert len(list(tmp_path.glob("delivered/*.json"))) == 1

    assert cognee_personal.remember("concise", kind="conclusion", peer="user") == key
    assert attempts == 3


def test_remember_persists_5xx_after_retry_budget(monkeypatch, tmp_path):
    attempts = 0

    def unavailable(_request, timeout):
        nonlocal attempts
        attempts += 1
        raise urllib.error.HTTPError("http://cognee", 503, "unavailable", None, None)

    monkeypatch.setenv("HONCHO_COGNEE_QUEUE_DIR", str(tmp_path))
    monkeypatch.setenv("HONCHO_COGNEE_RETRY_DELAYS", "0,0")
    monkeypatch.setattr(cognee_personal.urllib.request, "urlopen", unavailable)

    cognee_personal.remember("hello", kind="message", peer="user")
    assert attempts == 3
    assert len(list(tmp_path.glob("pending/*.json"))) == 1


def test_remember_moves_permanent_4xx_to_dlq(monkeypatch, tmp_path):
    monkeypatch.setenv("HONCHO_COGNEE_QUEUE_DIR", str(tmp_path))
    monkeypatch.setenv("HONCHO_COGNEE_RETRY_DELAYS", "0")
    monkeypatch.setattr(
        cognee_personal.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            urllib.error.HTTPError("http://cognee", 400, "bad record", None, None)
        ),
    )

    cognee_personal.remember("invalid", kind="message", peer="user")
    assert not list(tmp_path.glob("pending/*.json"))
    assert len(list(tmp_path.glob("dlq/*.json"))) == 1


def test_concurrent_replay_sends_each_record_once(monkeypatch, tmp_path):
    sent = []
    pending = tmp_path / "pending"
    pending.mkdir(parents=True)
    record = cognee_personal._record("once", "message", "user", "s:1")
    (pending / f"{record['idempotency_key']}.json").write_text(json.dumps(record))
    monkeypatch.setenv("HONCHO_COGNEE_QUEUE_DIR", str(tmp_path))
    monkeypatch.setattr(cognee_personal, "_send", lambda item: sent.append(item["idempotency_key"]))

    workers = [threading.Thread(target=cognee_personal.replay_pending) for _ in range(4)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()

    assert sent == [record["idempotency_key"]]


def test_next_write_replays_older_pending_record(monkeypatch, tmp_path):
    sent = []
    pending = tmp_path / "pending"
    pending.mkdir(parents=True)
    old = cognee_personal._record("old", "message", "user")
    (pending / f"{old['idempotency_key']}.json").write_text(json.dumps(old))
    monkeypatch.setenv("HONCHO_COGNEE_QUEUE_DIR", str(tmp_path))
    monkeypatch.setattr(cognee_personal, "_send", lambda record: sent.append(record["content"]))

    cognee_personal.remember("new", kind="message", peer="user")

    assert sorted(sent) == ["new", "old"]
    assert not list(pending.glob("*.json"))


class FakeSession:
    def __init__(self):
        self.messages = []

    def add_message(self, role, content):
        self.messages.append((role, content))


class FakeManager:
    def __init__(self):
        self.session = FakeSession()
        self.flushed = False

    def get_or_create(self, _key):
        return self.session

    def save(self, _session):
        self.flushed = True

    def _flush_session(self, _session):
        self.flushed = True


def test_sync_turn_preserves_honcho_before_cutover(monkeypatch):
    monkeypatch.delenv("HONCHO_COGNEE_CUTOVER", raising=False)
    monkeypatch.setattr(cognee_personal, "remember", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("Cognee write")))
    provider = HonchoMemoryProvider()
    manager = FakeManager()
    provider.__dict__["_manager"] = manager
    provider._session_key = "session"

    provider.sync_turn("user", "assistant")
    assert provider._sync_thread is not None
    provider._sync_thread.join(timeout=2)

    assert manager.session.messages == [("user", "user"), ("assistant", "assistant")]
    assert manager.flushed is True


def test_sync_turn_honcho_failure_before_cutover_never_routes_to_cognee(monkeypatch):
    monkeypatch.delenv("HONCHO_COGNEE_CUTOVER", raising=False)
    monkeypatch.setattr(cognee_personal, "remember", lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("Cognee write")))
    provider = HonchoMemoryProvider()
    manager = FakeManager()
    manager._flush_session = lambda _session: (_ for _ in ()).throw(RuntimeError("Honcho unavailable"))
    manager.save = lambda _session: (_ for _ in ()).throw(RuntimeError("Honcho unavailable"))
    provider.__dict__["_manager"] = manager
    provider._session_key = "session"

    provider.sync_turn("user", "assistant")
    assert provider._sync_thread is not None
    provider._sync_thread.join(timeout=2)

    assert manager.session.messages == [("user", "user"), ("assistant", "assistant")]


def test_sync_turn_routes_to_cognee_after_cutover(monkeypatch, tmp_path):
    writes = []
    marker = tmp_path / "cutover.json"
    marker.write_text(json.dumps({"active": True, "dataset": "hermes-personal"}))
    monkeypatch.setenv("HONCHO_COGNEE_CUTOVER", "1")
    monkeypatch.setenv("HONCHO_COGNEE_CUTOVER_MARKER", str(marker))
    monkeypatch.setattr(cognee_personal, "remember", lambda content, **kwargs: writes.append((content, kwargs)))
    provider = HonchoMemoryProvider()
    manager = FakeManager()
    provider.__dict__["_manager"] = manager
    provider._session_key = "session"

    provider.sync_turn("user", "assistant")
    assert provider._sync_thread is not None
    provider._sync_thread.join(timeout=2)

    assert writes == [
        ("user", {"kind": "message", "peer": "user", "source_id": ":user:0"}),
        ("assistant", {"kind": "message", "peer": "ai", "source_id": ":ai:0"}),
    ]
    assert manager.session.messages == []


def test_sync_turn_cutover_does_not_require_honcho_session(monkeypatch, tmp_path):
    writes = []
    marker = tmp_path / "cutover.json"
    marker.write_text(json.dumps({"active": True, "dataset": "hermes-personal"}))
    monkeypatch.setenv("HONCHO_COGNEE_CUTOVER", "1")
    monkeypatch.setenv("HONCHO_COGNEE_CUTOVER_MARKER", str(marker))
    monkeypatch.setattr(cognee_personal, "remember", lambda content, **_kwargs: writes.append(content))
    provider = HonchoMemoryProvider()
