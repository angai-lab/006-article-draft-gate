"""2回目の読み直しで見つかった抜け。1件ずつ、再現する形で残す。"""
import json

import pytest

from conftest import JOB, use
from draft_gate.checks import run_checks, strip_marks
from draft_gate.commands import cmd_status, log_path
from draft_gate.errors import GateError
from draft_gate.job import Job
from draft_gate.rules import load_rules
from draft_gate.runlog import append, read_log
from draft_gate.textnorm import numbers


def codes(work):
    return sorted({f.code for f in run_checks(Job(work, JOB), load_rules(work / "rules.toml")).findings})


def add(work, text, before="## まとめ"):
    p = work / "jobs" / JOB / "draft.md"
    s = p.read_text(encoding="utf-8")
    p.write_text(s.replace(before, text + "\n\n" + before), encoding="utf-8")


def swap(work, name, old, new):
    p = work / "jobs" / JOB / name
    s = p.read_text(encoding="utf-8")
    assert old in s
    p.write_text(s.replace(old, new), encoding="utf-8")


# 1. 一節を、数の途中から切る
@pytest.mark.parametrize("quote, body", [
    ("20万円から180万円。", "20万円から180万円になります[^c5]"),
    ("0万円から120万円がいちばん多い。", "0万円から120万円がいちばん多い価格帯です[^c4]"),
])
def test_quote_cut_inside_a_number(work, quote, body):
    use(work)
    d = work / "jobs" / JOB
    data = json.loads((d / "claims.json").read_text(encoding="utf-8"))
    cid = body[-3:-1]
    for c in data["claims"]:
        if c["id"] == cid:
            c["quote"] = quote
    (d / "claims.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert "C5" in codes(work)


def test_quote_cut_after_decimal_point(work):
    use(work)
    d = work / "jobs" / JOB
    src = d / "sources" / "sekou-memo.md"
    src.write_text(src.read_text(encoding="utf-8") + "\n下見は2.5日ほどかかることがある。\n", encoding="utf-8")
    data = json.loads((d / "claims.json").read_text(encoding="utf-8"))
    data["claims"].append({"id": "c12", "source": "sekou-memo.md", "quote": "5日ほどかかることがある。"})
    (d / "claims.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    add(work, "下見は5日ほどかかります[^c12]。")
    assert "C5" in codes(work)


def test_whole_number_quote_still_passes(work):
    use(work)
    assert codes(work) == []


# 2. 数字の間に、表示で消えるものをはさむ
@pytest.mark.parametrize("text", [
    "工事は3**4**日です[^c1]。",
    "工事は7*10*日です[^c2]。",
    "工事は3~~4~~日です[^c1]。",
    "工事は3[](https://sample-reform.example/)4日です[^c1]。",
])
def test_emphasis_cannot_join_digits(work, text):
    use(work)
    add(work, text)
    assert {"C6", "C7"} & set(codes(work))


@pytest.mark.parametrize("ch", ["͏", "️", "︀", "\x7f", "\x01", "\x00"])
def test_invisible_characters_are_refused(work, ch):
    use(work)
    add(work, f"工事は3{ch}4日です[^c1]。必{ch}ずお得です。")
    assert "C1" in codes(work)


# 3. 禁止の語を、強調で割る
@pytest.mark.parametrize("text", ["必**ず**お得です。", "*絶*対に安いです。", "必\\*ずお得です。", "格&ZeroWidthSpace;安です。", "必[](https://sample-reform.example/)ずです。"])
def test_emphasis_cannot_split_banned_word(work, text):
    use(work)
    add(work, text)
    assert {"C7", "C8"} & set(codes(work))


# 4. 参照式のリンク
@pytest.mark.parametrize("text", [
    "[こちら][a]\n\n[a]:\n//evil.example/x",
    "[こちら][a]\n\n> [a]: //evil.example/x",
    "[こちら][a]\n\n- [a]: //evil.example/x",
    "[こちら][a\\]b]\n\n[a\\]b]: //evil.example/x",
    "[こちら]\n\n[こちら]:\nmailto:x@evil.example",
])
def test_reference_links_are_refused(work, text):
    use(work)
    add(work, text)
    assert "C7" in codes(work)


# 5. https:// を割る・ほかの形の先
@pytest.mark.parametrize("text", [
    "https&colon;//evil.example/ へ。",
    "htt**ps**://evil.example/ へ。",
    "https:\\//evil.example/ へ。",
    "ftp://evil.example/x へ。",
    "連絡は info@evil.example へ。",
])
def test_split_or_other_schemes(work, text):
    use(work)
    add(work, text)
    assert "C7" in codes(work)


def test_mail_to_allowed_host_passes(work):
    use(work)
    add(work, "連絡は info@sample-reform.example へ。")
    assert codes(work) == []


# 6. 桁の語(十・百・京)
@pytest.mark.parametrize("text", ["工事は3百日から4百日です[^c1]。", "工事は3十日です[^c1]。", "工事は3京日です[^c1]。"])
def test_more_magnitude_words(work, text):
    use(work)
    add(work, text)
    assert "C6" in codes(work)


# 7. コンマは、3桁区切りの形だけ
def test_comma_only_groups_of_three():
    assert numbers("3,4日みておく") == ["3", "4"]
    assert numbers("1,5か月め") == ["1", "5"]
    assert numbers("1,200円と12,345,678円") == ["1200", "12345678"]
    assert numbers("2.5日") == ["2.5"]


# 8. URL の端に数を置く
def test_number_glued_to_url(work):
    use(work)
    add(work, "費用はhttps://sample-reform.example/?500万円です。")
    assert "C7" in codes(work)


# 9. 鎖はつながっているが、中身の欠けた記録
@pytest.mark.parametrize("event, data", [("exported", {}), ("approved", {})])
def test_log_line_missing_fields(work, event, data):
    use(work)
    append(log_path(work), at="2027-01-05T09:00:00+09:00", job=JOB, event=event, bundle="x" * 64, data=data)
    with pytest.raises(GateError):
        read_log(log_path(work))
    with pytest.raises(GateError):
        cmd_status(work)


# 10. その他
def test_nested_marks(work):
    use(work)
    assert strip_marks("必[^[^a]a]ず") == "必ず"
    add(work, "必[^[^c1]c1]ずお得です。")
    assert "C8" in codes(work)


def test_empty_title(work):
    use(work)
    swap(work, "draft.md", "# 浴室リフォームの工期と費用。先に知っておきたいこと", "# ")
    assert "C2" in codes(work)


def test_list_number_before_unit(work):
    use(work)
    add(work, "500. 万円です。")
    assert "C6" in codes(work)


@pytest.mark.parametrize("text, hit", [
    ("工事は三日で終わります。", True), ("満足は五%です。", True), ("三回うかがいます。", True),
    ("千円札を用意します。", False), ("一日で終わるとは限りません。", False), ("一回で済みます。", False),
])
def test_kanji_units(work, text, hit):
    use(work)
    add(work, text)
    assert ("C6" in codes(work)) is hit


# 別の AI に書かせたときに出た形: 脚注の定義の行が、印を外した「: …」として記事に出る
def test_footnote_definition_lines_are_refused(work):
    use(work)
    p = work / "jobs" / JOB / "draft.md"
    p.write_text(p.read_text(encoding="utf-8") + "\n\n[^c1]: 施工メモ\n", encoding="utf-8")
    assert "C4" in codes(work)
