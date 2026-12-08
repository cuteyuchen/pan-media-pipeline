import sys
import threading
from pathlib import Path


SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import prefetch_daemon as pd  # noqa: E402


class FakeJellyfin:
    def __init__(self, _url, _api_key):
        pass

    def sessions(self):
        return [
            {
                "UserName": "tester",
                "DeviceName": "living-room",
                "NowPlayingItem": {
                    "Type": "Episode",
                    "SeriesId": "series-1",
                    "SeriesName": "Test Show",
                    "ParentIndexNumber": 1,
                    "IndexNumber": 2,
                    "Name": "Episode 2",
                },
            }
        ]


class FakePrefetcher:
    def __init__(self, _args, _mount, _cache):
        self.lock = threading.RLock()
        self.status = {
            "current_playing": None,
            "last_ttl_check": None,
        }

    def start(self):
        pass

    def enqueue(self, _targets, _reason=""):
        pass

    def save_status(self):
        pass


def test_main_keeps_polling_after_active_episode(monkeypatch, tmp_path):
    monkeypatch.setattr(pd, "running", True)
    monkeypatch.setattr(pd, "Jellyfin", FakeJellyfin)
    monkeypatch.setattr(pd, "Prefetcher", FakePrefetcher)
    monkeypatch.setattr(pd, "cleanup_ttl", lambda *_args, **_kwargs: (0, 0.0))
    monkeypatch.setattr(
        pd,
        "find_window",
        lambda *_args, **_kwargs: [
            {"id": "episode-2", "name": "Episode 2", "path": str(tmp_path / "ep2.mkv")}
        ],
    )

    sleep_calls = 0

    def fake_sleep(_seconds):
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls >= 2:
            monkeypatch.setattr(pd, "running", False)

    monkeypatch.setattr(pd.time, "sleep", fake_sleep)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "prefetch_daemon.py",
            "--window",
            "2",
            "--poll-sec",
            "1",
            "--ttl-check-sec",
            "3600",
        ],
    )
    monkeypatch.setenv("JELLYFIN_API_KEY", "test")
    monkeypatch.setenv("QUARK_MOUNT", str(tmp_path))
    monkeypatch.setenv("VFS_CACHE", str(tmp_path / "vfs" / "alist"))

    assert pd.main() == 0
    assert sleep_calls >= 2
