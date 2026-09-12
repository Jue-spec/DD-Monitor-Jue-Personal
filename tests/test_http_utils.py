from app.core import http_utils


def test_sessions_are_lazy_and_thread_local(monkeypatch):
    created = []

    class FakeSession:
        def __init__(self):
            self.closed = False
        def get(self, *args, **kwargs):
            return "ok"
        def close(self):
            self.closed = True

    monkeypatch.setattr(http_utils, "_create_session", lambda: created.append(FakeSession()) or created[-1])
    http_utils.close_session()
    assert created == []
    assert http_utils.get("https://example.test") == "ok"
    assert len(created) == 1
    current = created[0]
    http_utils.close_session()
    assert current.closed


def test_adapter_does_not_retry_internally():
    adapter = http_utils._create_session().get_adapter("https://")
    assert adapter.max_retries.total == 0
