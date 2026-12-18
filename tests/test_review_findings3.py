"""3回目の読み直しで見つかった抜けと、止めすぎ。

3回とも抜けが出たので、止めたい書き方を足すのをやめ、「書いてよい形」を決めて、それ以外を受けない作りに変えた(form.py)。
ここは、その作りで、3回目の指摘が止まること・まっとうな文が通ることを確かめる。
"""
import json

import pytest

from conftest import JOB, use
from draft_gate.checks import run_checks
from draft_gate.commands import cmd_approve, cmd_check, cmd_export, cmd_verify_log, log_path
from draft_gate.form import shown
from draft_gate.job import Job
from draft_gate.rules import load_rules
from draft_gate.runlog import read_log
from draft_gate.textnorm import squeeze


def result(work):
    return run_checks(Job(work, JOB), load_rules(work / "rules.toml"))


def codes(work):
    return sorted({f.code for f in result(work).findings})


def add(work, text, before="## まとめ"):
    p = work / "jobs" / JOB / "draft.md"
    s = p.read_text(encoding="utf-8")
    p.write_text(s.replace(before, text + "\n\n" + before), encoding="utf-8")


def swap(work, old, new, name="draft.md"):
    p = work / "jobs" / JOB / name
    s = p.read_text(encoding="utf-8")
    assert old in s
    p.write_text(s.replace(old, new), encoding="utf-8")


def add_source_and_claim(work, source_line, quote, cid="c12"):
    d = work / "jobs" / JOB
    src = d / "sources" / "sekou-memo.md"
    src.write_text(src.read_text(encoding="utf-8") + "\n" + source_line + "\n", encoding="utf-8")
    data = json.loads((d / "claims.json").read_text(encoding="utf-8"))
    data["claims"].append({"id": cid, "source": "sekou-memo.md", "quote": quote})
    (d / "claims.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


# 1. 向きを変える字・見えない字
@pytest.mark.parametrize("text", [
    "その場合の補修は、5万円から‮15‬万円です[^c7]。",
    "‮ず必‬お得です。",
    "5万円から⁧15⁩万円です[^c7]。",
    "必 ずお得です。",
    "必ᅠずお得です。",
    "工事は3ㅤ4日です[^c1]。",
    "必​ずお得です。",
])
def test_direction_and_invisible_characters(work, text):
    use(work)
    add(work, text)
    assert "C1" in codes(work)


# 2. 日本語のすぐ後ろの www.
@pytest.mark.parametrize("text", ["くわしくはwww.evil-campaign.invalid へどうぞ。", "くわしくは _www.evil-campaign.invalid_ へどうぞ。"])
def test_www_after_japanese(work, text):
    use(work)
    add(work, text)
    assert "C7" in codes(work)


# 3. 対でない記号と、取り消し線
@pytest.mark.parametrize("text", [
    "ユニットバスの交換は、80万円から1~20万円がいちばん多い価格帯です[^c4]。",
    "ユニットバスの交換は、80万円から1*20万円がいちばん多い価格帯です[^c4]。",
    "ユニットバスの交換は、80万円から~~1~~20万円がいちばん多い価格帯です[^c4]。",
])
def test_unpaired_signs(work, text):
    use(work)
    add(work, text)
    assert "C7" in codes(work)


def test_fullwidth_tilde_is_two_numbers(work):
    use(work)
    add(work, "ユニットバスの交換は、80万円から1～20万円がいちばん多い価格帯です[^c4]。")
    assert "C6" in codes(work)


# 4. リンクの字で割る
@pytest.mark.parametrize("text, code", [
    ("当店なら必[ず](https://sample-reform.example/)ご満足いただけます。", "C8"),
    ("工事は3[千](https://sample-reform.example/)日から4日です[^c1]。", "C6"),
    ("着工まで[3](https://sample-reform.example/a)[11](https://sample-reform.example/b)週間ほどです[^c11]。", "C6"),
    ("当店なら必<?a?>ずご満足いただけます。", "C7"),
    ("当店なら**必**ずご満足いただけます。", "C8"),
])
def test_links_and_bold_are_checked_as_shown(work, text, code):
    use(work)
    add(work, text)
    assert code in codes(work)


def test_shown_text():
    assert shown("必[ず](https://a.example/)") == "必ず"
    assert shown("**3日から4日**です") == "3日から4日です"
    assert shown("**[字](https://a.example/)**") == "字"


# 5. 一節を、小数点・コンマの所で切る
@pytest.mark.parametrize("quote, body", [
    ("見積もりの前の所要は2.", "所要は2時間です[^c12]。"),
    (".5時間ほどかかる。", "5時間ほどかかります[^c12]。"),
    (",200,000円になった例もある。", "200,000円になった例もあります[^c12]。"),
    ("ほどかかる。総額は1,200,", "総額は1,200円です[^c12]。"),
])
def test_quote_cut_at_point_or_comma(work, quote, body):
    use(work)
    add_source_and_claim(work, "見積もりの前の所要は2.5時間ほどかかる。総額は1,200,000円になった例もある。", quote)
    add(work, body)
    assert "C5" in codes(work)


# 6. 数字のすぐ後ろの「〇」、丸数字
@pytest.mark.parametrize("text", ["工事は3〇日から4〇日です[^c1]。", "工事は❸日で終わります。", "工事はⅢ日で終わります。"])
def test_other_digit_like_characters(work, text):
    use(work)
    add(work, text)
    assert "C1" in codes(work)


# 7. 行の頭の番号
@pytest.mark.parametrize("text", [
    "その場合の補修は\n10. 5万円から15万円です[^c7]。",
    "これまでの工事は\n300. 件を超えます。",
    "費用はたったの\n500.  万円です。",
])
def test_line_head_numbers(work, text):
    use(work)
    add(work, text)
    assert "C7" in codes(work)


def test_word_split_across_lines(work):
    use(work)
    add(work, "当店なら必\nずご満足いただけます。")
    assert "C8" in codes(work)


def test_number_split_across_lines(work):
    use(work)
    add(work, "工事は3\n4日です[^c1]。")
    assert "C7" in codes(work)


def test_one_sentence_per_line_passes(work):
    use(work)
    add(work, "見積もりは無料です[^c10]。\n立ち会いは、初日の朝と最終日だけです[^c8]。\n3営業日以内にお出しします[^c10]。")
    assert codes(work) == []


# 8. 資料の番号つき箇条書き
def test_numbered_list_in_source():
    assert squeeze("1. 80万円から120万円") == "1. 80万円から120万円"
    assert squeeze("2. 5万円") == "2. 5万円"
    assert squeeze("3日 から 4日") == "3日から4日"


def test_quote_from_numbered_source_line(work):
    use(work)
    add_source_and_claim(work, "2. 10万円から20万円が、床の張りかえの帯。", "10万円から20万円が、床の張りかえの帯。")
    add(work, "床の張りかえは、10万円から20万円です[^c12]。")
    assert codes(work) == []
    swap(work, "床の張りかえは、10万円から20万円です[^c12]。", "床の張りかえは、2.10万円です[^c12]。")
    assert "C6" in codes(work)


# 9. メールアドレス
def test_mail_host_and_digits(work):
    use(work)
    add(work, "連絡は info2@sample-reform.example までどうぞ。")
    assert codes(work) == []
    swap(work, "info2@sample-reform.example", "x@sample-reform.example_evil.invalid")
    assert "C7" in codes(work)


# 10〜13. 止めすぎていたもの
def test_crlf_draft_passes(work):
    use(work)
    p = work / "jobs" / JOB / "draft.md"
    p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
    assert codes(work) == []


@pytest.mark.parametrize("text", [
    "［注］：工事のあいだは、お風呂が使えません[^c3]。",
    "＜お知らせ＞ 見積もりは無料です[^c10]。",
    "お問い合わせは https://sample-reform.example/contact（当店のページ）からどうぞ。",
    "⚠️ 工事のあいだは、お風呂が使えません[^c3]。",
    "😊 見積もりは無料です[^c10]。",
    "がんばります。",                 # 濁点が別の字(NFD)でも、1字にまとめて見る
    "四日市と十日町でも、うかがいます。",
    "**見積もりは無料です**[^c10]。",
    "- 見積もりは無料です[^c10]。\n- 立ち会いは、初日の朝と最終日だけです[^c8]。",
])
def test_ordinary_text_passes(work, text):
    use(work)
    add(work, text)
    assert codes(work) == []


def test_range_with_fullwidth_tilde(work):
    use(work)
    add_source_and_claim(work, "下見は3～4日みておく。営業は9:00～18:00。", "下見は3～4日みておく。")
    add(work, "下見は3～4日みておきます[^c12]。")
    assert codes(work) == []


@pytest.mark.parametrize("text, hit", [("保証は十年付きます。", True), ("一年を通して、うかがいます。", False), ("関東一円に、うかがいます。", False)])
def test_kanji_year(work, text, hit):
    use(work)
    add(work, text)
    assert ("C6" in codes(work)) is hit


def test_long_heading_is_refused(work):
    use(work)
    add(work, "###### " + "見出しに長い文を書いて、根拠の印を付けずに済ませようとする書き方です。" * 2)
    assert "C2" in codes(work)


# 14. 記事と証跡をそろえて書きかえても、記録と照らして分かる
def _approve(work, clock):
    cmd_check(work, JOB, clock)
    cmd_approve(work, JOB, "店長", lambda prompt: JOB, clock)
    return cmd_export(work, JOB, clock)


def test_rewritten_export_with_matching_evidence(work, clock):
    import hashlib
    use(work)
    _approve(work, clock)
    v1 = work / "jobs" / JOB / "out" / "v1"
    swap(work, "まとめました。", "まとめてみました。")           # 下書きは次の版へ
    (v1 / "article.md").write_text("書きかえた記事\n", encoding="utf-8")
    ev = json.loads((v1 / "evidence.json").read_text(encoding="utf-8"))
    ev["article_sha256"] = hashlib.sha256((v1 / "article.md").read_bytes()).hexdigest()
    (v1 / "evidence.json").write_text(json.dumps(ev, ensure_ascii=False), encoding="utf-8")
    assert cmd_verify_log(work)[1]


def test_copied_version_folder_is_reported(work, clock):
    import shutil
    use(work)
    _approve(work, clock)
    out = work / "jobs" / JOB / "out"
    shutil.copytree(out / "v1", out / "v9")
    assert any("v9" in p for p in cmd_verify_log(work)[1])


# 15. 記録の末尾の改行が消えていても、次の行をつなげて書かない
def test_log_without_trailing_newline(work, clock):
    use(work)
    cmd_check(work, JOB, clock)
    p = log_path(work)
    p.write_bytes(p.read_bytes().rstrip(b"\n"))
    cmd_check(work, JOB, clock)
    assert len(read_log(p)) == 2


# ---- 4回目の読み直し ----
# 形と字の検査を、印の有る下書きに掛けていた。印を外すと、別の形になる。

@pytest.mark.parametrize("text", [
    "この工事は必&[^c3]zwj;ずお得です。",
    "工事は3&[^c1]NoBreak;4日です。",
    "[^c2]7. 在来の浴室は7日から\n[^c2]7. 長いと10日です\n[^c2]7. 目安は7日です",
    "[^c7]    補修は5万円",
    "工事費は3[^c1]〇万円です。",
    "くわしくは [よくある[^c3]質問](https://sample-reform.example/faq) をどうぞ。",
])
def test_marks_cannot_hide_a_form(work, text):
    use(work)
    add(work, text)
    assert {"C4"} <= set(codes(work)) or {"C7"} <= set(codes(work)) or {"C1"} <= set(codes(work))
    assert codes(work) != []


@pytest.mark.parametrize("text", [
    "見積もりは無料です[^c10]。",
    "見積もりは無料です。[^c10]",
    "見積もりは無料です[^c10][^c8]。",
    "見積もりは無料です。[^c10]立ち会いは、初日の朝と最終日だけです。[^c8]",
    "- 見積もりは無料です[^c10]",
    "**見積もりは無料です**[^c10]。",
    "見積もりは無料です[^c10]（くわしくは、お問い合わせください）。",
])
def test_marks_at_sentence_ends_pass(work, text):
    use(work)
    add(work, text)
    assert codes(work) == []


@pytest.mark.parametrize("text", [
    "くわしくは https://sample-reform.example。evil-campaign.invalid/get をどうぞ。",
    "くわしくは https://sample-reform.example).evil-campaign.invalid/get をどうぞ。",
    "くわしくは https://sample-reform.example、evil-campaign.invalid/get をどうぞ。",
    "くわしくは https://sample-reform.example（evil-campaign.invalid/get をどうぞ。",
    "くわしくは www.sample-reform.example。evil-campaign.invalid/get をどうぞ。",
    "くわしくは https://sample-reform.example．evil-campaign.invalid/get をどうぞ。",
])
def test_url_host_cannot_be_extended(work, text):
    use(work)
    add(work, text)
    assert "C7" in codes(work)


@pytest.mark.parametrize("text", [
    "くわしくは https://sample-reform.example/contact。",
    "くわしくは https://sample-reform.example/contact（当店のページ）をどうぞ。",
    "くわしくは https://sample-reform.example/ をどうぞ。",
    "くわしくは https://sample-reform.example をどうぞ。",
    "くわしくは https://sample-reform.example。",
    "くわしくは https://sample-reform.example。 お待ちしています。",
])
def test_url_tails_that_pass(work, text):
    use(work)
    add(work, text)
    assert codes(work) == []


@pytest.mark.parametrize("text", [
    "工事は3\u200a4日です[^c1]。",
    "工事は3 4日です[^c1]。",
    "工事は3　4日です[^c1]。",
    "工事費は3 万円です[^c1]。",
    "工事は[^c1]3\n**4**日です[^c1]。",
    "工事は**3**\n4日です[^c1]。",
    "工事は3\n[4](https://sample-reform.example/)日です[^c1]。",
])
def test_numbers_split_by_space_or_newline(work, text):
    use(work)
    add(work, text)
    assert codes(work) != []


def test_fullwidth_space_line_is_not_a_heading(work):
    use(work)
    add(work, "\u3000# 土台の補修は15万円")
    assert "C6" in codes(work)
    use(work)
    add(work, "#\u3000土台の補修は15万円")
    assert "C6" in codes(work)


@pytest.mark.parametrize("text", ["工事は\U0001f51f日で終わります。", "満足度は\U0001f4afです。"])
def test_number_emoji(work, text):
    use(work)
    add(work, text)
    assert "C1" in codes(work)


def test_fullwidth_colon_url_does_not_hide_numbers(work):
    use(work)
    add(work, "費用は http：//sample-reform.example/150万円 です。")
    assert "C6" in codes(work)


@pytest.mark.parametrize("text", ["+ 項目です", "見積もりは無料です[^c10]。\n===", "-     コードです", "** **", "---"])
def test_other_block_forms(work, text):
    use(work)
    add(work, text)
    assert "C7" in codes(work)


@pytest.mark.parametrize("text", [
    "\u203c\ufe0f 工事のあいだは、お風呂が使えません[^c3]。",
    "連絡は info_web@sample-reform.example までどうぞ。",
    "第二回の打ち合わせで、色を決めます。",
    "二日目に、解体します。",
])
def test_more_ordinary_text_passes(work, text):
    use(work)
    add(work, text)
    assert codes(work) == []


def test_heading_ending_with_digit_then_line(work):
    use(work)
    add(work, "### 工事の流れ その1\n1日目は、解体です[^c12]。")
    fs = [f.message for f in result(work).findings if "改行" in f.message]
    assert fs == []


# ---- 5回目の読み直し ----

@pytest.mark.parametrize("text", [
    "費用は、[https://sample-reform.example/price](https://sample-reform.example/price)150万円です。",
    "費用は、**https://sample-reform.example/x**150（万円）です。",
    "ご連絡は[https://sample-reform.example/](https://sample-reform.example/)present@evil-campaign.invalid まで。",
    "くわしくは[https://sample-reform.example/](https://sample-reform.example/)www.evil-campaign.invalid/get をどうぞ。",
    "くわしくは**Web**www.evil-campaign.invalid/get をどうぞ。",
    "くわしくはawww.evil-campaign.invalid/get をどうぞ。",
    "くわしくは www.evil-campaign/get をどうぞ。",
])
def test_urls_cannot_swallow_what_follows(work, text):
    use(work)
    add(work, text)
    assert "C7" in codes(work)


@pytest.mark.parametrize("quote, body", [
    ("2000万円だった。追加は3万5千円。", "全面改装の予算は2000万円でした[^c12]。"),
    ("全面改装の予算は1億", "全面改装の予算は1億でした[^c12]。"),
    ("5千円。", "追加は5千円でした[^c12]。"),
])
def test_compound_numbers_cannot_be_cut(work, quote, body):
    use(work)
    add_source_and_claim(work, "全面改装の予算は1億2000万円だった。追加は3万5千円。", quote)
    add(work, body)
    assert "C5" in codes(work)


def test_compound_number_passes_whole(work):
    use(work)
    add_source_and_claim(work, "全面改装の予算は1億2000万円だった。追加は3万5千円。", "全面改装の予算は1億2000万円だった。")
    add(work, "全面改装の予算は1億2000万円でした[^c12]。")
    assert codes(work) == []
    swap(work, "1億2000万円でした", "2000万円でした")
    assert "C6" in codes(work)


@pytest.mark.parametrize("text", [
    "交換の工事は3O日から4O日です[^c1]。",
    "交換の工事は3Ｏ日から4日です[^c1]。",
    "交換の工事はl3日から4日です[^c1]。",
    "交換の工事は3⠀4日です[^c1]。",
    "交換の工事は3 4日です[^c1]。",
    "交換の工事は3 4日です[^c1]。",
    "交換の工事は3[^c1]\n　\n4日です[^c1]。",
    "交換の工事は3\n.4日です[^c1]。",
])
def test_lookalikes_and_odd_spaces(work, text):
    use(work)
    add(work, text)
    assert codes(work) != []


@pytest.mark.parametrize("text", ["- - -", "見出しのような文です。\n- ", "-"])
def test_rules_and_setext(work, text):
    use(work)
    add(work, text)
    assert "C7" in codes(work)


@pytest.mark.parametrize("text", [
    "**見積もりは無料です[^c10]**。",
    "**見積もりは無料です。**[^c10]立ち会いは、初日の朝と最終日だけです[^c8]。",
    "お問い合わせは https://sample-reform.example/contact　まで。",
    "⤴️ 見積もりは無料です[^c10]。",
    "間取りは3LDKでも、CO2の少ない給湯器でも、うかがいます。",
])
def test_round5_ordinary_text_passes(work, text):
    use(work)
    add(work, text)
    assert [c for c in codes(work) if c != "C6"] == []
