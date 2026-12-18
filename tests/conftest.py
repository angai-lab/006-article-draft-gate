import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "sample-data"
JOB = "2027-01-yokushitsu"


@pytest.fixture
def work(tmp_path):
    """見本を写した作業フォルダ。下書きは、まだ無い。"""
    w = tmp_path / "work"
    w.mkdir()
    shutil.copy(SAMPLE / "rules.toml", w / "rules.toml")
    shutil.copytree(SAMPLE / "jobs", w / "jobs")
    return w


def use(work: Path, example: str = "good") -> Path:
    """見本の下書きを置く。"""
    d = work / "jobs" / JOB
    for name in ("draft.md", "claims.json"):
        shutil.copy(SAMPLE / "examples" / example / name, d / name)
    return d


class FakeClock:
    """時刻を1秒ずつ進める。テストの記録を毎回同じにするため。"""

    def __init__(self):
        self.n = 0

    def __call__(self):
        self.n += 1
        return f"2027-01-05T09:00:{self.n:02d}+09:00"


@pytest.fixture
def clock():
    return FakeClock()
