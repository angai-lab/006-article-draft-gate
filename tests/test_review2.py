"""2度目の読み直しで見つかった抜け。1件ずつ、再現する形で置く。AI とネットワークは、差し替える。"""
import io
import json
import time

import pytest

from conftest import JOB, SAMPLE
from draft_flow import agents, fetch as fetch_mod
from draft_flow.fetch import FetchRefused, Reply, _codec, _parser_ok, check_url, fetch, system_transport, to_text
from draft_flow.flow import _parse_writer, _start, research, revise, run, unfinished
from draft_flow.flowrules import FlowRules, load_flow_rules
from draft_gate.checks import Finding, _clean_hit
from draft_gate.commands import cmd_approve, cmd_check, cmd_status
from draft_gate.errors import GateError, Refused
from draft_gate.job import Job, bundle_hash
from draft_gate.rules import load_rules
from draft_gate.runlog import read_log
from test_flow_run import ANSWER, FakeAi, answer, passing, resolve, transport

SECRET = "製品の保証は10年です。"


def html(text: str) -> str:
    return to_text(text.encode("utf-8"), "text/html; charset=utf-8")


def frules(**kw) -> FlowRules:
    base = dict(ai_command=("claude",), researcher_model="m", writer_model="m", ai_timeout=5, max_rounds=3, max_runs_per_day=3,
                hosts=("maker.example",), allow_local=False, max_pages=3, max_bytes=100_000, fetch_timeout=5, max_source_chars=60_000)
    base.update(kw)
    return FlowRules(**base)


# ---- 取る所: 隠した文 ----

@pytest.mark.parametrize("tag", ['<div hidden/>', '<p style="display:none"/>', '<span hidden/>', '<noscript/>', '<template/>', '<iframe/>', '<title/>'])
def test_self_closed_hidden_tag_stays_open(tag):
    assert SECRET not in html(f"<p>見える文。</p>{tag}{SECRET}</div>")


@pytest.mark.parametrize("page", [
    f'<div><table><tr><td style="display:none">x</div>{SECRET}</td></tr></table></div>',
    f'<div><noscript></div>{SECRET}</noscript></div>',
    f'<div><template></div>{SECRET}</template></div>',
    f'<div><select></div>{SECRET}</select></div>',
    f'<p style="display:none" style="">{SECRET}</p>',
])
def test_outer_close_does_not_leave_hidden_part(page):
    assert SECRET not in html(page)


@pytest.mark.parametrize("style", ["display:/**/none", r"display:n\6f ne", "opacity:0.0", "opacity:.0", "font-size:0.0px", "font:0/0 a",
                                   "position:absolute;left:-9999px", "height:0;overflow:hidden", "transform:scale(0)"])
def test_inline_hiding_styles(style):
    assert SECRET not in html(f'<p style="{style}">{SECRET}</p><p>見える文。</p>')


def test_visible_styles_are_kept():
    assert "見える" in html('<p style="opacity:0.5;font-size:10px;height:20px">見える</p>')


def test_tabs_do_not_join_digits():
    assert "10年" not in html("<p>保証は1\t0年です。</p>") and "123" not in html("<pre>1\t2\t3</pre>")
    assert "2024105" not in to_text("2024\t10\t5\n".encode(), "text/plain") and "a12b" not in to_text(b"a1\r2b", "text/plain")


def test_omitted_closing_tags_keep_visible_text():
    assert "見える文は3年です。" in html("<html><head><title>t</title><body><p>見える文は3年です。</p></body></html>")
    out = html("<p hidden>かくす<p>見える文</p><p>次の段落。</p>")
    assert "見える文" in out and "次の段落。" in out and "かくす" not in out
    # head の中の noscript は、閉じるまで文にしない(<body> の札で、外に出さない)
    assert SECRET not in html(f"<head><noscript><body>{SECRET}")


def test_bidi_override_page_is_refused():
    with pytest.raises(FetchRefused) as e:
        html("<p>保証は‮01‬年です。</p>")
    assert e.value.kind == "odd_html"


def test_deep_nesting_is_fast_and_refused():
    start = time.monotonic()
    with pytest.raises(FetchRefused):
        html("<b>" * 20000 + "</i>" * 20000 + "x")
    assert "ok" in html("<b>" * 3000 + "ok" + "</b>" * 3000)
    assert time.monotonic() - start < 3


def test_parser_self_check():
    assert _parser_ok()


# ---- 取る所: 文字コード ----

def test_charset_is_read_like_a_browser():
    sjis = "製品の保証は10年です。".encode("shift_jis")
    # コメントの中、説明文の中の「charset=」は、宣言ではない
    assert _codec("text/html", b"<!-- <meta charset=shift_jis> --><p>") == "utf-8"
    assert _codec("text/html", b'<meta name="description" content="charset=shift_jis">') == "utf-8"
    assert SECRET not in to_text(b"<!-- <meta charset=shift_jis> --><p>" + sjis + b"</p>", "text/html")
    # BOM が在れば、宣言より先
    assert _codec("text/html", b"\xef\xbb\xbf<meta charset=shift_jis>") == "utf-8-sig"
    # ほんものの宣言は、拾う
    assert _codec("text/html", b'<meta charset="Shift_JIS">') == "shift_jis"
    assert _codec("text/html", b'<meta http-equiv="Content-Type" content="text/html; charset=euc-jp">') == "euc_jp"
    # ISO-2022-JP は使わない
    assert _codec("text/html; charset=iso-2022-jp", b"") == "utf-8"


# ---- 取る所: 先と通信 ----

def test_bad_first_url_with_fragment_is_refused_not_crashed():
    for url in ("https://[x#f", "https://maker.example／x#f"):
        with pytest.raises(FetchRefused):
            fetch(url, frules(), transport, resolve)


def test_ipv4_is_preferred_and_translated_v6_is_private():
    assert check_url("https://maker.example/", frules(), lambda h: ["2606:2800:220:1:248:1893:25c8:1946", "93.184.216.34"]) == "93.184.216.34"
    with pytest.raises(FetchRefused) as e:
        check_url("https://maker.example/", frules(), lambda h: ["::ffff:0:7f00:1"])
    assert e.value.kind == "private"


def test_total_deadline_cuts_a_slow_peer(monkeypatch):
    def slow(url, address, timeout, max_bytes, deadline, opened):
        time.sleep(5)
    monkeypatch.setattr(fetch_mod, "_transfer", slow)
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        system_transport("https://maker.example/", "93.184.216.34", 0.1, 1000)
    assert time.monotonic() - start < 2


class _Sock:
    def __init__(self, data):
        self.data, self.sent = data, b""

    def makefile(self, *a, **k):
        return io.BytesIO(self.data)

    def sendall(self, b):
        self.sent += b

    def close(self):
        pass


def test_declared_big_page_is_too_big_and_path_is_quoted(monkeypatch):
    import http.client
    sock = _Sock(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 5000\r\n\r\n" + b"x" * 5000)
    monkeypatch.setattr(http.client.HTTPConnection, "connect", lambda self: setattr(self, "sock", sock))
    reply = system_transport("http://127.0.0.1:8765/製品/保証.html", None, 5, 1000)
    assert reply.truncated and len(reply.body) == 1000
    assert b"GET /%E8%A3%BD%E5%93%81/%E4%BF%9D%E8%A8%BC.html " in sock.sent


# ---- 決まりの読み込みと、AI の呼び方 ----

def _rules_file(work, old, new):
    f = work / "rules.toml"
    text = f.read_text(encoding="utf-8")
    assert old in text
    f.write_text(text.replace(old, new), encoding="utf-8")


@pytest.mark.parametrize("old,new", [
    ('ai_command = ["claude"]', 'ai_command = ["claude", "--dangerously-skip-permissions"]'),
    ('ai_command = ["claude"]', 'ai_command = ["--help"]'),
    ('ai_command = ["claude"]', 'ai_command = ["sh -c x"]'),
    ('[flow]', '[flow]\nresearcher_model = "--dangerously-skip-permissions"'),
    ('[flow]', '[flow]\nmax_source_chars = 999999999999'),
    ('[research]', '[research]\nmax_bytes = 999999999999999'),
    ('hosts = ["127.0.0.1"]', 'hosts = ["127.0.0.1", "maker.example"]'),
])
def test_loose_rule_values_are_refused(work, old, new):
    _rules_file(work, old, new)
    with pytest.raises(GateError):
        load_flow_rules(work / "rules.toml")


@pytest.mark.parametrize("host", ["github.io", "blogspot.com", "s3.amazonaws.com", "herokuapp.com"])
def test_open_hosting_names_are_refused(work, host):
    _rules_file(work, 'hosts = ["127.0.0.1"]', f'hosts = ["{host}"]')
    _rules_file(work, "allow_local = true", "allow_local = false")
    with pytest.raises(GateError):
        load_flow_rules(work / "rules.toml")


def test_researcher_may_open_only_listed_hosts():
    cmd = agents.build_command(frules(hosts=("maker.example", "example.co.jp")), "researcher")
    allowed = cmd[cmd.index("--allowedTools") + 1].split(",")
    assert allowed == ["WebSearch", "WebFetch(domain:maker.example)", "WebFetch(domain:*.maker.example)",
                       "WebFetch(domain:example.co.jp)", "WebFetch(domain:*.example.co.jp)"]


def test_agent_output_that_cannot_be_read_is_failed():
    class Done:
        returncode, stderr, stdout = 0, "", "[" * 200000
    with pytest.raises(agents.AgentError) as e:
        agents.call(frules(), "writer", "x", runner=lambda *a, **k: Done())
    assert e.value.kind == "failed"

    def nul(*a, **k):
        raise ValueError("embedded null byte")
    with pytest.raises(agents.AgentError):
        agents.call(frules(), "writer", "x", runner=nul)


# ---- 回す流れ ----

def test_files_stay_untouched_while_waiting_for_the_ai(work, clock):
    passing(work, clock)
    cmd_approve(work, JOB, "店長", lambda prompt: JOB, clock)
    job, rules = Job(work, JOB), load_rules(work / "rules.toml")
    before = bundle_hash(job, rules)
    seen = {}

    def ai(role, prompt):
        # AI を待つあいだに落ちても、版は頼む前のまま(承認は外れない)
        seen["same"] = bundle_hash(job, rules) == before and not job.prev_draft.exists() and not job.prev_note.exists()
        raise SystemExit(143)

    with pytest.raises(SystemExit):
        revise(work, JOB, "まとめを短く", ai=ai, clock=clock)
    assert seen["same"] and bundle_hash(job, rules) == before
    assert cmd_status(work)[0][0].state == "承認済み"
    assert read_log(work / "log.jsonl")[-1].event == "run_finished" and not unfinished(work, JOB)


def test_unfinished_run_is_noticed(work, clock):
    passing(work, clock)
    _start(work, load_flow_rules(work / "rules.toml"), Job(work, JOB), clock, "revise")
    assert unfinished(work, JOB)


def test_capital_web_name_is_not_overwritten(work, clock):
    job = Job(work, JOB)
    mine = job.sources_dir / "Web-01.txt"
    mine.write_text("人が置いた資料。\n", encoding="utf-8")
    found = research(work, JOB, answer=ANSWER, transport=transport, resolve=resolve, clock=clock)
    assert [n for n, _, _ in found.saved] == ["web-02.txt"]
    assert mine.read_text(encoding="utf-8") == "人が置いた資料。\n"
    with pytest.raises(GateError, match="Web-01.txt"):
        run(work, JOB, do_research=False, ai=FakeAi(writer=[answer()]), clock=clock)


def test_control_characters_in_claims_are_refused():
    bad = {"claims": [{"id": "c1", "source": "x\x1b[1A\x1b[2K検査に通りました", "quote": "q"}]}
    with pytest.raises(agents.AgentError):
        _parse_writer(f"=====DRAFT=====\n# 題\n=====CLAIMS=====\n{json.dumps(bad)}\n=====END=====\n")
    # 理由の文は、どこから作っても、制御の字を出さない
    assert "\x1b" not in Finding("C5", 1, "資料「x\x1b[1A」").render()


def test_retry_looks_at_the_stop_switch(work, clock):
    calls = []

    def ai(role, prompt):
        calls.append(role)
        (work / "STOP").write_text("", encoding="utf-8")
        raise agents.AgentError("timeout", "遅い")

    with pytest.raises(Refused, match="止めるスイッチ"):
        run(work, JOB, do_research=False, ai=ai, clock=clock)
    assert calls == ["writer"]


def test_research_input_mistakes_do_not_use_the_daily_count(work, clock):
    _rules_file(work, 'hosts = ["127.0.0.1"]', "hosts = []")
    for _ in range(8):
        with pytest.raises(GateError, match="開いてよい先"):
            research(work, JOB, answer=ANSWER, transport=transport, resolve=resolve, clock=clock)
    assert not (work / "log.jsonl").exists()
    _rules_file(work, "hosts = []", 'hosts = ["127.0.0.1"]')
    Job(work, JOB).origin.write_text("{こわれた", encoding="utf-8")
    with pytest.raises(GateError, match="origin.json"):
        research(work, JOB, answer=ANSWER, transport=transport, resolve=resolve, clock=clock)
    assert not (work / "log.jsonl").exists()


def test_daily_cap_is_counted_under_the_log_lock(work, clock):
    _rules_file(work, "max_runs_per_day = 6", "max_runs_per_day = 1")
    flow, job = load_flow_rules(work / "rules.toml"), Job(work, JOB)
    _start(work, flow, job, clock, "research")
    # 先に「上限の内」と数えていても、書く直前に数えなおす
    with pytest.raises(Refused, match="もう 1 回"):
        _start(work, flow, job, clock, "research")
    assert [e.event for e in read_log(work / "log.jsonl")] == ["run_started"]


def test_restore_trouble_does_not_hide_the_reason_or_the_end_line(work, clock):
    passing(work, clock)
    good = (work / "rules.toml").read_bytes()

    def ai(role, prompt):
        (work / "rules.toml").write_text("[approval\n", encoding="utf-8")
        raise agents.AgentError("auth", "ログイン切れ")

    with pytest.raises(agents.AgentError, match="ログイン切れ"):
        revise(work, JOB, "短く", ai=ai, clock=clock)
    (work / "rules.toml").write_bytes(good)
    assert read_log(work / "log.jsonl")[-1].event == "run_finished"


def test_revise_needs_a_passing_version(work, clock):
    from conftest import use
    use(work, "bad-number") if (SAMPLE / "examples" / "bad-number").is_dir() else use(work)
    job = Job(work, JOB)
    job.draft.write_text(job.draft.read_text(encoding="utf-8") + "\n保証は10年です。\n", encoding="utf-8")
    with pytest.raises(Refused, match="まだ検査に通っていません"):
        revise(work, JOB, "短く", ai=FakeAi(writer=[answer()]), clock=clock)
    assert not job.prev_draft.exists() and not (work / "log.jsonl").exists()


# ---- 関所: C9 と一節 ----

def _c9(work, clock, line, note="まとめを、もう少しやわらかく"):
    out = revise(work, JOB, note, ai=FakeAi(writer=[answer(extra_line=line)] * 3), clock=clock)
    return [f.message for f in out.result.findings if f.code == "C9"]


def test_must_not_in_brief_does_not_allow_the_word(work, clock):
    brief = Job(work, JOB).brief
    brief.write_text(brief.read_text(encoding="utf-8").replace('must_not = [', 'must_not = ["ダイキンの名前は出さない", "業界初とは書かない", '), encoding="utf-8")
    passing(work, clock)
    assert any("ダイキン" in m for m in _c9(work, clock, "当店は、ダイキンの製品も扱います。"))
    assert any("業界初" in m for m in _c9(work, clock, "この工法は、業界初です。"))


def test_latin_name_inside_a_longer_word_is_new(work, clock):
    src = Job(work, JOB).sources_dir / "faq.md"
    src.write_text(src.read_text(encoding="utf-8") + "\n型番は XBATH2000 です。\n", encoding="utf-8")
    passing(work, clock)
    assert any("BATH" in m for m in _c9(work, clock, "当店は、BATH の取り扱いも始めました。"))


@pytest.mark.parametrize("line", ["当店は、ダイ・キンの製品も扱います。", "当店は、ダイ キンの製品も扱います。"])
def test_split_katakana_name_is_joined(work, clock, line):
    passing(work, clock)
    assert any("ダイキン" in m for m in _c9(work, clock, line))


def test_ordinary_middle_dot_words_are_not_names(work, clock):
    passing(work, clock)
    assert _c9(work, clock, "バス・トイレの工事も、ご相談ください。", note="バスとトイレの工事も相談できる、と1文足して") == []


def test_empty_quote_and_zero_quote_min(work):
    assert not _clean_hit("abc", "")
    _rules_file(work, "quote_min = 8", "quote_min = 0")
    with pytest.raises(GateError, match="quote_min"):
        load_rules(work / "rules.toml")


def test_number_checks_look_at_the_same_occurrence(work, clock):
    page = "<p>A案は総額120万円から、三十日です。B案は追加20万円から、三十五日です。</p>".encode("utf-8")
    fake = json.dumps({"pages": [{"url": "http://127.0.0.1:8765/a.html", "quotes": ["20万円から、三十"]}]}, ensure_ascii=False)
    found = research(work, JOB, answer=fake, transport=lambda *a: Reply(200, "text/html; charset=utf-8", "", page, False), resolve=resolve, clock=clock)
    assert found.saved == [] and found.dropped == 1


def test_same_page_in_capital_letters_is_one_page():
    page = fetch("HTTPS://Maker.Example/a.html#top", frules(), transport, resolve)
    assert page.url == "https://maker.example/a.html"
