"""検査(C1〜C8)。受入条件 A1〜A4。"""
import json

import pytest

from conftest import JOB, SAMPLE, use
from draft_gate.checks import run_checks, split_sentences
from draft_gate.job import Job
from draft_gate.rules import load_rules

EXPECTED = json.loads((SAMPLE / "expected.json").read_text(encoding="utf-8"))


def check(work):
    return run_checks(Job(work, JOB), load_rules(work / "rules.toml"))


def codes(work):
    return sorted(f.code for f in check(work).findings)


@pytest.mark.parametrize("example", sorted(EXPECTED))
def test_examples_match_expected(work, example):
    use(work, example)
    assert codes(work) == sorted(EXPECTED[example])


def edit(work, old, new, name="draft.md"):
    p = work / "jobs" / JOB / name
    s = p.read_text(encoding="utf-8")
    assert old in s, old
    p.write_text(s.replace(old, new), encoding="utf-8")


def test_number_not_in_source_is_stopped_with_line(work):  # A1
    use(work)
    edit(work, "工事は3日から4日です[^c1]", "工事は2日から4日です[^c1]")
    f = check(work).findings
    assert [(x.code, x.line) for x in f] == [("C6", 7)]
    assert "「2」" in f[0].message


def test_number_is_matched_as_a_whole_number(work):
    # 一節に 30 があっても、本文の 3 は通さない
    use(work)
    edit(work, "見積もりは無料です[^c10]。", "見積もりは無料です[^c10]。過去の補修は3件でした[^c6x]。")
    edit(work, '{"id": "c11"', '{"id": "c6x", "source": "sekou-memo.md", "quote": "過去30件のうち4件で、補修が必要だった。"},\n    {"id": "c11"', "claims.json")
    assert [(f.code, "「3」" in f.message) for f in check(work).findings] == [("C6", True)]


def test_fullwidth_digits_are_the_same_number(work):
    use(work)
    edit(work, "工事は3日から4日です[^c1]", "工事は３日から４日です[^c1]")
    assert check(work).ok


def test_sentence_with_number_but_no_mark_is_stopped(work):  # A3
    use(work)
    edit(work, "寒くなる前に動きはじめると、落ち着いて決められます。", "所要は40分ほどです。")
    assert codes(work) == ["C6"]


def test_mark_after_the_full_stop_belongs_to_that_sentence(work):
    use(work)
    edit(work, "工事は3日から4日です[^c1]。", "工事は3日から4日です。[^c1]")
    assert check(work).ok


def test_kanji_numerals_with_units_are_stopped(work):  # A3
    use(work)
    edit(work, "寒くなる前に動きはじめると、落ち着いて決められます。", "保証は二年間です。費用は百二十万円でした。三十万ほど増えます。")
    assert codes(work) == ["C6", "C6", "C6"]


def test_ordinary_words_with_kanji_numerals_pass(work):
    use(work)
    edit(work, "寒くなる前に動きはじめると、落ち着いて決められます。", "十分に乾かします。一人で決めなくて大丈夫です。一番多い相談です。80万円は目安ではありません。")
    # 最後の文の 80 は印が無いので止まる。漢数字の誤検知は無いこと
    assert [f.message[:2] for f in check(work).findings] == ["数「"]


def test_heading_number_must_be_in_some_quote(work):
    use(work)
    edit(work, "## 工事は何日かかるか", "## 工事は3日から")
    assert check(work).ok
    edit(work, "## 工事は3日から", "## 工事は3日から9日")  # 3 と 9 がそろった一節は無い
    assert codes(work) == ["C6"]


def test_ordered_lists_are_refused(work):
    # 行の頭の「10. 5万円」は、表示では段落の続きの数に見える。番号つきの箇条書きは、形として受けない
    use(work)
    edit(work, "## まとめ\n", "## まとめ\n\n1. 現地を見る\n2. 見積もりを受け取る\n")
    assert "C7" in codes(work)


def test_bullets_pass(work):
    use(work)
    edit(work, "## まとめ\n", "## まとめ\n\n- 現地を見る\n- 見積もりを受け取る\n")
    assert check(work).ok


def test_digits_in_an_allowed_url_are_not_numbers(work):
    use(work)
    edit(work, "https://sample-reform.example/contact", "https://sample-reform.example/contact2027")
    assert check(work).ok


def test_quote_must_exist_verbatim(work):  # A2
    use(work)
    edit(work, "土台の補修は5万円から15万円。", "土台の補修は5万円から15万円ほど。", "claims.json")
    assert "C5" in codes(work)


def test_quote_may_span_a_line_break_in_the_source(work):
    use(work)
    p = work / "jobs" / JOB / "sources" / "sekou-memo.md"
    p.write_text(p.read_text(encoding="utf-8").replace("土台の補修は5万円から15万円。", "土台の補修は5万円から\n  15万円。"), encoding="utf-8")
    assert check(work).ok


@pytest.mark.parametrize("quote,code", [("3日から4日", "C5"), ("あ" * 121, "C5")])
def test_quote_length_limits(work, quote, code):
    use(work)
    edit(work, "ユニットバスからユニットバスへの交換は、工事が3日から4日。", quote, "claims.json")
    assert code in codes(work)


def test_source_outside_the_folder_is_not_accepted(work):
    use(work)
    edit(work, '"source": "faq.md", "quote": "無料です。', '"source": "../../../rules.toml", "quote": "無料です。', "claims.json")
    f = [x for x in check(work).findings if x.code == "C5"]
    assert f and "sources フォルダにありません" in f[0].message


def test_mark_without_claim_and_unused_claim(work):
    use(work)
    edit(work, "[^c1]", "[^zz]")
    assert codes(work).count("C4") == 2  # 印に当たる根拠が無い / c1 が使われていない


def test_duplicate_claim_id(work):
    use(work)
    edit(work, '"id": "c2"', '"id": "c1"', "claims.json")
    assert "C4" in codes(work)


def test_mark_on_heading_is_refused(work):
    use(work)
    edit(work, "## 費用の目安", "## 費用の目安[^c4]")
    assert codes(work) == ["C4"]


@pytest.mark.parametrize("body", ["", "not json", "[]", '{"claims": [{"id": "c1"}]}', '{"claims": [{"id": "c 1", "source": "a", "quote": "b"}]}'])
def test_broken_claims_file(work, body):
    use(work)
    (work / "jobs" / JOB / "claims.json").write_text(body, encoding="utf-8")
    assert "C1" in codes(work)


def test_source_in_another_encoding(work):
    use(work)
    (work / "jobs" / JOB / "sources" / "old.txt").write_bytes("古いメモ".encode("cp932"))
    f = [x for x in check(work).findings if x.code == "C1"]
    assert f and "old.txt" in f[0].message


def test_no_sources(work):
    use(work)
    for p in (work / "jobs" / JOB / "sources").iterdir():
        p.unlink()
    assert "C1" in codes(work)


def test_empty_draft_and_missing_title(work):
    use(work)
    d = work / "jobs" / JOB / "draft.md"
    d.write_text("\n\n", encoding="utf-8")
    assert codes(work)[0] == "C1"
    use(work)
    edit(work, "# 浴室リフォーム", "浴室リフォーム")
    assert "C2" in codes(work)


def test_title_and_body_length(work):
    use(work)
    edit(work, "# 浴室リフォームの工期と費用。先に知っておきたいこと", "# " + "長" * 33)
    assert codes(work) == ["C2"]
    use(work)
    d = work / "jobs" / JOB / "draft.md"
    d.write_text("# 短い\n\n## まとめ\n\n短い本文です。\n", encoding="utf-8")
    (work / "jobs" / JOB / "claims.json").write_text('{"claims": []}', encoding="utf-8")
    assert codes(work) == ["C2"]


def test_required_heading(work):
    use(work)
    edit(work, "## まとめ", "## おわりに")
    assert codes(work) == ["C3"]


@pytest.mark.parametrize("link,ok", [
    ("https://sample-reform.example/a", True),
    ("https://www.sample-reform.example/a", True),
    ("[問い合わせ](https://sample-reform.example/contact)", True),
    ("https://sample-reform.example.evil.invalid/a", False),
    ("https://evil-sample-reform.example/a", False),
    ("http://present-campaign.invalid/get", False),
    ("[こちら](https://present-campaign.invalid/get)", False),
    ("[こちら](/local/page)", False),
    ("[メール](mailto:someone@present-campaign.invalid)", False),
    ("![絵](https://tracker.invalid/pixel.png)", False),
    ("www.present-campaign.invalid", False),
    ('<a href="https://sample-reform.example/">当店</a>', False),
    ("<b>当店</b>のページ", False),
])
def test_links(work, link, ok):  # A4
    use(work)
    edit(work, "https://sample-reform.example/contact", link)
    assert (codes(work) == []) is ok
    if not ok:
        assert set(codes(work)) == {"C7"}


@pytest.mark.parametrize("phrase", ["絶対", "Ｎｏ.１", "今だけ"])
def test_banned_phrases_including_fullwidth(work, phrase):  # A4
    use(work)
    edit(work, "寒くなる前に動きはじめると、落ち着いて決められます。", f"当店は{phrase}です。")
    assert "C8" in codes(work)


def test_banned_phrase_in_title(work):
    use(work)
    edit(work, "# 浴室リフォームの工期と費用。先に知っておきたいこと", "# 浴室リフォームは格安で")
    assert codes(work) == ["C8"]


def test_split_sentences_keeps_line_numbers():
    s = split_sentences("# 題\n\n一つめです[^a]。二つめです。\n- 三つめ[^b]\n")
    assert [(x.line, x.text, x.marks, x.heading) for x in s] == [
        (1, "題", (), True),
        (3, "一つめです。", ("a",), False),
        (3, "二つめです。", (), False),
        (4, "三つめ", ("b",), False),
    ]
