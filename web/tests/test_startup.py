from app import main


class SlowStorage:
    """Answers only from the third try, like SeaweedFS while it is coming up."""

    def __init__(self, fail: int):
        self.fail = fail
        self.calls = 0

    def ensure_bucket(self) -> None:
        self.calls += 1
        if self.calls <= self.fail:
            raise ConnectionError("Could not connect to the endpoint URL")


async def test_the_bucket_is_created_once_the_storage_is_up(monkeypatch):
    monkeypatch.setattr(main, "BUCKET_RETRY_SECONDS", 0.0)
    storage = SlowStorage(fail=2)
    assert await main._ensure_bucket(storage, "b") is True
    assert storage.calls == 3


async def test_it_gives_up_after_the_last_try(monkeypatch):
    monkeypatch.setattr(main, "BUCKET_RETRY_SECONDS", 0.0)
    monkeypatch.setattr(main, "BUCKET_TRIES", 4)
    storage = SlowStorage(fail=99)
    assert await main._ensure_bucket(storage, "b") is False
    assert storage.calls == 4
