"""作りの決まりを、コードで確かめる。"""
import re

from conftest import ROOT

SRC = sorted((ROOT / "src" / "draft_gate").glob("*.py"))


def test_no_network_no_subprocess_no_ai():
    # このツールは AI を呼ばず、ネットワークにつながず、ほかのプログラムを起動しない
    banned = re.compile(r"^\s*(?:import|from)\s+(socket|http|urllib\.request|requests|httpx|subprocess|smtplib|ftplib|anthropic|openai)\b", re.M)
    for p in SRC:
        assert not banned.search(p.read_text(encoding="utf-8")), p.name


def test_no_business_words_in_code():
    # 業務ごとの言葉は、決まり(rules.toml)と見本に置く。コードに埋めない
    for p in SRC:
        text = p.read_text(encoding="utf-8")
        for word in ("リフォーム", "浴室", "店長", "sample-reform"):
            assert word not in text, f"{p.name}: {word}"


def test_only_standard_library():
    stdlib = {"argparse", "dataclasses", "datetime", "hashlib", "json", "os", "pathlib", "re", "shutil", "sys", "tempfile", "time", "tomllib", "typing", "unicodedata", "urllib"}
    for p in SRC:
        for m in re.finditer(r"^(?:import|from)\s+([a-z_]+)", p.read_text(encoding="utf-8"), re.M):
            assert m.group(1) in stdlib, f"{p.name}: {m.group(1)}"
