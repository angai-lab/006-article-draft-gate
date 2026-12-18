"""作ったあとの読み直しで見つかった抜け。1件ずつ、再現する形で残す。"""
import json
import subprocess
import sys
import threading

import pytest

from conftest import JOB, use
from draft_gate.checks import run_checks
from draft_gate.cli import main
from draft_gate.commands import cmd_approve, cmd_check, cmd_export, cmd_status, cmd_verify_log, log_path
from draft_gate.errors import GateError
from draft_gate.job import Job
from draft_gate.rules import load_rules
from draft_gate.runlog import read_log


def findings(work):
    return [(f.code, f.line) for f in run_checks(Job(work, JOB), load_rules(work / "rules.toml")).findings]


def add(work, text, before="## まとめ"):
    p = work / "jobs" / JOB / "draft.md"
    s = p.read_text(encoding="utf-8")
    assert before in s
    p.write_text(s.replace(before, text + "\n\n" + before), encoding="utf-8")
    return s[: s.index(before)].count("\n") + 1


def codes(work):
    return sorted({c for c, _ in findings(work)})


# 1. 印で語を割っても、書き出す形で検査する
@pytest.mark.parametrize("text, code", [
    ("これは絶[^c3]対に安いです。", "C8"),
    ("くわしくは htt[^c3]ps://evil.example/get へ。", "C7"),
    ('<[^c3]a href="//evil.example">ここ<[^c3]/a>', "C7"),
])
def test_marks_cannot_split_words(work, text, code):
    use(work)
    p = work / "rules.toml"
    p.write_text(p.read_text(encoding="utf-8").replace('banned_phrases = [', 'banned_phrases = ["絶対", '), encoding="utf-8")
    add(work, text)
    assert code in codes(work)


def test_zero_width_cannot_split_banned_word(work):
    use(work)
    add(work, "業界​最安です。")
    assert "C8" in codes(work)


# 2. URL のすぐ後ろに続けた文の数
@pytest.mark.parametrize("text", [
    "詳しくはhttps://sample-reform.example/faqにあるとおり工期は45日で費用は300万円です。",
    "詳しくは(https://sample-reform.example/faq）工期は45日です。",
])
def test_number_after_url_is_checked(work, text):
    use(work)
    line = add(work, text)
    assert ("C6", line) in findings(work)


def test_url_query_does_not_split_sentence(work):
    use(work)
    add(work, "くわしくは https://sample-reform.example/faq?id=3 をご覧ください。")
    assert findings(work) == []


def test_url_followed_by_japanese_period_is_allowed(work):
    use(work)
    add(work, "くわしくは https://sample-reform.example。")
    assert findings(work) == []


# 3. 桁の語
@pytest.mark.parametrize("old, new", [
    ("5万円から15万円です[^c7]", "5千万円から15億円です[^c7]"),
    ("80万円から120万円が", "80円から120万円が"),
])
def test_magnitude_words_are_part_of_the_number(work, old, new):
    use(work)
    p = work / "jobs" / JOB / "draft.md"
    s = p.read_text(encoding="utf-8")
    assert old in s
    p.write_text(s.replace(old, new), encoding="utf-8")
    assert "C6" in codes(work)


# 4. 資料の空白をはさんだ数字を、つなげない
def test_spaced_digits_do_not_join(work):
    use(work)
    d = work / "jobs" / JOB
    (d / "sources" / "extra.md").write_text("ユニットバス交換 2 4 日の表\n", encoding="utf-8")
    c = json.loads((d / "claims.json").read_text(encoding="utf-8"))
    c["claims"].append({"id": "x1", "source": "extra.md", "quote": "ユニットバス交換 2 4 日の表"})
    (d / "claims.json").write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")
    line = add(work, "標準の工期は24日です[^x1]。")
    assert ("C6", line) in findings(work)


# 5. 見出しは「# 」の形だけ
@pytest.mark.parametrize("text", ["#補修は5日で15万円ぽっきり", "####### 交換は80日、120件の実績。"])
def test_hash_lines_are_not_headings(work, text):
    use(work)
    line = add(work, text)
    assert ("C6", line) in findings(work)


# 6. リンクの抜け
@pytest.mark.parametrize("text", [
    "[当店][r]\n\n[r]: //evil.example/x",
    "[当店][r]\n\n[r]: https://evil.example/x",
    "[当店](\n//evil.example/x\n)",
    "<a\nhref=//evil.example\n>",
    "<!-- かくした文 -->",
    "https://evil.example;.sample-reform.example/",
    "https://evil.example,.sample-reform.example/",
    "https://evil.example\\.sample-reform.example/x",
    "https://[evil",
    "https://evil.example／.x",
])
def test_link_tricks_are_stopped(work, text):
    use(work)
    add(work, text)
    assert "C7" in codes(work)


def test_angle_brackets_are_refused_but_bare_url_passes(work):
    # 山かっこの URL は、3回目の読み直しのあと、形として受けないことにした(半角の < > を使う記法を、まとめて止める)
    use(work)
    add(work, "<https://sample-reform.example/contact>")
    assert codes(work) == ["C7"]


def test_bare_url_and_link_pass(work):
    use(work)
    add(work, "くわしくは [よくある質問](https://sample-reform.example/faq) と https://sample-reform.example/contact をどうぞ。")
    assert findings(work) == []


# 7. 長い英語の跡で落ちない
def test_bad_inputs_give_one_line_errors(work, capsys):
    use(work)
    d = work / "jobs" / JOB
    (d / "claims.json").write_text("[" * 200000, encoding="utf-8")
    assert main(["--work", str(work), "check", JOB]) == 1
    assert "C1" in capsys.readouterr().out
    use(work)
    (work / "log.jsonl").unlink()
    (work / "log.jsonl").mkdir()
    assert main(["--work", str(work), "status"]) == 2
    assert "Traceback" not in capsys.readouterr().err


@pytest.mark.parametrize("body", ['approval = "x"\n', "article = [1]\n[approval]\napprovers = [\"店長\"]\n"])
def test_rules_with_wrong_table_type(work, body):
    (work / "rules.toml").write_text(body, encoding="utf-8")
    with pytest.raises(GateError):
        load_rules(work / "rules.toml")


# 8. 同時に打っても、記録が切れない
def test_parallel_checks_keep_the_chain(work):
    use(work)
    errors = []

    def run():
        try:
            cmd_check(work, JOB)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=run) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert [e.seq for e in read_log(log_path(work))] == list(range(1, 9))


def test_parallel_processes_keep_the_chain(work):
    use(work)
    procs = [subprocess.Popen([sys.executable, "-m", "draft_gate", "--work", str(work), "check", JOB],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for _ in range(6)]
    assert [p.wait() for p in procs] == [0] * 6
    assert len(read_log(log_path(work))) == 6


def test_stale_lock_is_reported(work, monkeypatch):
    use(work)
    (work / "log.jsonl.lock").write_text("")
    import draft_gate.runlog as rl
    t = [0.0]
    monkeypatch.setattr(rl.time, "monotonic", lambda: t.__setitem__(0, t[0] + 6) or t[0])
    monkeypatch.setattr(rl.time, "sleep", lambda s: None)
    with pytest.raises(GateError, match="lock"):
        cmd_check(work, JOB)


# 9. 書き出すのは、版を計算した中身そのもの
def test_export_uses_the_bytes_it_hashed(work, monkeypatch):
    use(work)
    cmd_check(work, JOB)
    cmd_approve(work, JOB, "店長", lambda prompt: JOB)
    draft = work / "jobs" / JOB / "draft.md"
    approved = draft.read_bytes()
    import draft_gate.commands as cm
    real = cm.job_status

    def swap_after(job, rules, entries, d=None):
        out = real(job, rules, entries, d)
        draft.write_text("# 差し替えた題\n\n承認していない文。\n", encoding="utf-8")
        return out

    monkeypatch.setattr(cm, "job_status", swap_after)
    _, dest, _ = cmd_export(work, JOB)
    article = (dest / "article.md").read_text(encoding="utf-8")
    assert "承認していない文" not in article
    assert article.startswith(approved.decode("utf-8").split("\n")[0])


# 11. まっとうな文を止めない
@pytest.mark.parametrize("text", [
    "店長は「いまの浴室がユニットバスなら、工事は3日から4日です。」と話します[^c1]。",
    "人一倍、ていねいに工事します。",
    "費用は数千円から変わることもあります。",
])
def test_ordinary_prose_passes(work, text):
    use(work)
    add(work, text)
    assert findings(work) == []


def test_square_metre_sign_is_not_a_number(work):
    use(work)
    add(work, "広さは㎡で見ます。")
    assert findings(work) == []


def test_bom_is_accepted(work):
    d = use(work)
    (d / "draft.md").write_bytes(b"\xef\xbb\xbf" + (d / "draft.md").read_bytes())
    assert findings(work) == []
    cmd_check(work, JOB)
    cmd_approve(work, JOB, "店長", lambda prompt: JOB)
    _, dest, _ = cmd_export(work, JOB)
    assert (dest / "article.md").read_bytes()[:3] != b"\xef\xbb\xbf"


# 12. 黙って消えない
def test_odd_folder_names_are_reported(work, capsys):
    (work / "jobs" / "My_Job").mkdir()
    assert cmd_status(work)[1] == ["My_Job"]
    main(["--work", str(work), "status"])
    assert "My_Job" in capsys.readouterr().out


def test_verify_log_without_work_folder(tmp_path):
    with pytest.raises(GateError):
        cmd_verify_log(tmp_path / "nowhere")
