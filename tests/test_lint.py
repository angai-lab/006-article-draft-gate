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


FLOW = sorted((ROOT / "src" / "draft_flow").glob("*.py"))


def test_gate_does_not_depend_on_flow():
    # 関所は、回す係を知らない。回す係が無くても、関所だけで動く
    for p in SRC:
        assert "draft_flow" not in p.read_text(encoding="utf-8"), p.name


def test_flow_network_and_ai_are_in_one_file_each():
    # ネットワークに出るのは fetch.py だけ、ほかのプログラムを起動するのは agents.py だけ。見る所を1つにする
    net = re.compile(r"^\s*(?:import|from)\s+(socket|http\.client|urllib\.request|requests|httpx|smtplib|ftplib)\b", re.M)
    proc = re.compile(r"^\s*(?:import|from)\s+(subprocess|os|pty|multiprocessing)\b|os\.system|os\.popen", re.M)
    for p in FLOW:
        text = p.read_text(encoding="utf-8")
        assert bool(net.search(text)) == (p.name == "fetch.py"), p.name
        assert bool(proc.search(text)) == (p.name == "agents.py"), p.name
        assert not re.search(r"^\s*(?:import|from)\s+(anthropic|openai)\b", text, re.M), p.name


def test_flow_never_approves_or_exports():
    for p in FLOW:
        text = p.read_text(encoding="utf-8")
        assert "cmd_approve" not in text and "cmd_export" not in text and '"approved"' not in text, p.name


def test_flow_has_no_business_words_and_only_standard_library():
    stdlib = {"argparse", "codecs", "http", "signal", "ssl", "threading", "time", "unicodedata", "dataclasses", "hashlib", "html", "ipaddress", "json", "pathlib", "re", "socket", "subprocess", "sys", "tempfile", "tomllib", "typing", "urllib", "draft_gate"}
    for p in FLOW:
        text = p.read_text(encoding="utf-8")
        for word in ("リフォーム", "浴室", "店長", "sample-reform", "ユニットバス"):
            assert word not in text, f"{p.name}: {word}"
        for m in re.finditer(r"^(?:import|from)\s+([a-z_]+)", text, re.M):
            assert m.group(1) in stdlib, f"{p.name}: {m.group(1)}"
