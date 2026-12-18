"""承認・書き出し・記録。受入条件 A5〜A12。"""
import hashlib
import json

import pytest

from conftest import JOB, use
from draft_gate.commands import cmd_approve, cmd_check, cmd_export, cmd_new, cmd_status, cmd_verify_log, log_path
from draft_gate.errors import GateError, Refused
from draft_gate.runlog import read_log


def yes(_prompt):
    return JOB


def approved(work, clock):
    use(work)
    cmd_check(work, JOB, clock)
    return cmd_approve(work, JOB, "店長", yes, clock)


def state(work):
    return cmd_status(work)[0][0].state


def edit(work, name, old, new):
    p = work / "jobs" / JOB / name
    s = p.read_text(encoding="utf-8")
    assert old in s
    p.write_text(s.replace(old, new), encoding="utf-8")


def test_states_in_order(work, clock):
    assert state(work) == "下書き待ち"
    use(work, "bad-number")
    assert state(work) == "検査で不合格"
    use(work)
    assert state(work) == "承認待ち"
    cmd_check(work, JOB, clock)
    cmd_approve(work, JOB, "店長", yes, clock)
    assert state(work) == "承認済み"
    cmd_export(work, JOB, clock)
    assert state(work) == "書き出し済み"


def test_cannot_approve_a_version_that_fails_the_checks(work, clock):  # A5
    use(work, "bad-link")
    cmd_check(work, JOB, clock)
    with pytest.raises(Refused, match="検査に通っていません"):
        cmd_approve(work, JOB, "店長", yes, clock)
    assert [e.event for e in read_log(log_path(work))] == ["checked"]


def test_cannot_approve_without_reading_the_current_review(work, clock):
    use(work)
    with pytest.raises(Refused, match="見比べる紙"):
        cmd_approve(work, JOB, "店長", yes, clock)
    cmd_check(work, JOB, clock)
    # 通るままの直しでも、版が変われば紙は古い
    edit(work, "draft.md", "落ち着いて決められます。", "落ち着いて決められます。ご相談ください。")
    with pytest.raises(Refused, match="いまの版のものではありません"):
        cmd_approve(work, JOB, "店長", yes, clock)


def test_review_is_removed_when_the_check_fails(work, clock):
    use(work)
    cmd_check(work, JOB, clock)
    review = work / "jobs" / JOB / "review.md"
    assert review.is_file()
    use(work, "bad-words")
    cmd_check(work, JOB, clock)
    assert not review.exists()


def test_cannot_export_before_approval(work, clock):  # A6
    use(work)
    cmd_check(work, JOB, clock)
    with pytest.raises(Refused, match="承認済みの版だけ"):
        cmd_export(work, JOB, clock)
    assert not (work / "jobs" / JOB / "out").exists()


@pytest.mark.parametrize("target,old,new", [
    ("draft.md", "落ち着いて決められます。", "落ち着いて決められます。ご相談ください。"),
    ("claims.json", '"id": "c1", "source"', '"id": "c1",  "source"'),
    ("sources/sekou-memo.md", "所要は40分ほど。", "所要は60分ほど。"),
    ("sources/koe.md", "見積もりだけでも", "見積だけでも"),
    ("brief.toml", "他社との比較", "他社の話"),
])
def test_any_change_after_approval_voids_it(work, clock, target, old, new):  # A7
    approved(work, clock)
    edit(work, target, old, new)
    assert state(work) == "承認待ち"
    with pytest.raises(Refused):
        cmd_export(work, JOB, clock)


def test_changing_the_rules_voids_the_approval(work, clock):  # A7
    approved(work, clock)
    p = work / "rules.toml"
    p.write_text(p.read_text(encoding="utf-8").replace('"今だけ"]', '"今だけ", "激安"]'), encoding="utf-8")
    assert state(work) == "承認待ち"


def test_adding_a_source_voids_the_approval(work, clock):  # A7
    approved(work, clock)
    (work / "jobs" / JOB / "sources" / "extra.md").write_text("あとから足した資料", encoding="utf-8")
    assert state(work) == "承認待ち"


def test_only_listed_people_can_approve(work, clock):  # A9
    use(work)
    cmd_check(work, JOB, clock)
    with pytest.raises(Refused, match="approvers"):
        cmd_approve(work, JOB, "AIアシスタント", yes, clock)


def test_wrong_confirmation_does_not_approve(work, clock):
    use(work)
    cmd_check(work, JOB, clock)
    with pytest.raises(Refused, match="承認していません"):
        cmd_approve(work, JOB, "店長", lambda _p: "y", clock)
    assert state(work) == "承認待ち"


def test_change_while_the_person_is_reading_is_caught(work, clock):
    use(work)
    cmd_check(work, JOB, clock)

    def swap(_prompt):
        edit(work, "draft.md", "見積もりは無料です[^c10]。", "見積もりは無料です[^c10]。 ")
        return JOB

    with pytest.raises(Refused, match="変わりました"):
        cmd_approve(work, JOB, "店長", swap, clock)
    assert "approved" not in [e.event for e in read_log(log_path(work))]


def test_approve_twice_records_once(work, clock):
    approved(work, clock)
    cmd_approve(work, JOB, "店長", lambda _p: pytest.fail("2回めは聞かない"), clock)
    assert [e.event for e in read_log(log_path(work))].count("approved") == 1


def test_export_writes_clean_article_and_evidence(work, clock):  # A6
    approved(work, clock)
    status, dest, fresh = cmd_export(work, JOB, clock)
    assert fresh and dest.name == "v1"
    article = (dest / "article.md").read_text(encoding="utf-8")
    assert "[^" not in article and "工事は3日から4日です。" in article
    ev = json.loads((dest / "evidence.json").read_text(encoding="utf-8"))
    assert ev["approved_by"] == "店長" and ev["version"] == 1 and ev["bundle"] == status.bundle
    assert ev["article_sha256"] == hashlib.sha256((dest / "article.md").read_bytes()).hexdigest()
    assert [s["name"] for s in ev["sources"]] == ["faq.md", "koe.md", "sekou-memo.md"]
    assert cmd_verify_log(work) == (3, [])


def test_export_twice_adds_nothing(work, clock):  # A10
    approved(work, clock)
    cmd_export(work, JOB, clock)
    before = sorted(p.name for p in (work / "jobs" / JOB / "out").iterdir())
    _, dest, fresh = cmd_export(work, JOB, clock)
    assert not fresh and dest.name == "v1"
    assert sorted(p.name for p in (work / "jobs" / JOB / "out").iterdir()) == before == ["v1"]
    assert [e.event for e in read_log(log_path(work))].count("exported") == 1


def test_fix_and_reapprove_goes_to_the_next_version(work, clock):  # A10
    approved(work, clock)
    _, v1, _ = cmd_export(work, JOB, clock)
    first = (v1 / "article.md").read_bytes()
    edit(work, "draft.md", "落ち着いて決められます。", "落ち着いて決められます。ご相談ください。")
    cmd_check(work, JOB, clock)
    cmd_approve(work, JOB, "店長", yes, clock)
    _, v2, fresh = cmd_export(work, JOB, clock)
    assert fresh and v2.name == "v2"
    assert (v1 / "article.md").read_bytes() == first
    assert "ご相談ください" in (v2 / "article.md").read_text(encoding="utf-8")


def test_unlogged_output_folder_is_not_overwritten(work, clock):
    approved(work, clock)
    stray = work / "jobs" / JOB / "out" / "v1"
    stray.mkdir(parents=True)
    (stray / "article.md").write_text("だれかが置いた記事", encoding="utf-8")
    with pytest.raises(GateError, match="上書きしません"):
        cmd_export(work, JOB, clock)
    assert (stray / "article.md").read_text(encoding="utf-8") == "だれかが置いた記事"


def test_edited_export_is_noticed(work, clock):
    approved(work, clock)
    _, dest, _ = cmd_export(work, JOB, clock)
    (dest / "article.md").write_text("書きかえた", encoding="utf-8")
    s = cmd_status(work)[0][0]
    assert s.state == "書き出し済み(要確認)" and s.note
    assert cmd_verify_log(work)[1]
    with pytest.raises(GateError, match="書きかえられています"):
        cmd_export(work, JOB, clock)


def lines(work):
    return log_path(work).read_bytes().split(b"\n")[:-1]


def write(work, rows):
    log_path(work).write_bytes(b"\n".join(rows) + b"\n")


def test_log_edit_delete_insert_are_detected(work, clock):  # A11
    approved(work, clock)
    cmd_export(work, JOB, clock)
    rows = lines(work)
    assert len(rows) == 3
    write(work, [rows[0], rows[1].replace("店長".encode(), "社長".encode()), rows[2]])
    with pytest.raises(GateError, match="記録が合いません"):
        cmd_status(work)
    write(work, [rows[0], rows[2]])
    with pytest.raises(GateError, match="2 行目"):
        cmd_verify_log(work)
    write(work, [rows[0], rows[0], rows[1], rows[2]])
    with pytest.raises(GateError, match="2 行目"):
        cmd_verify_log(work)
    write(work, rows)
    assert cmd_verify_log(work) == (3, [])


def test_forged_approval_line_does_not_count(work, clock):  # A11
    use(work)
    status, _ = cmd_check(work, JOB, clock)
    forged = json.dumps({"seq": 2, "at": "2027-01-05T09:00:09+09:00", "job": JOB, "event": "approved",
                         "bundle": status.bundle, "data": {"by": "店長"}, "prev": "f" * 64}, ensure_ascii=False)
    with open(log_path(work), "ab") as f:
        f.write(forged.encode("utf-8") + b"\n")
    with pytest.raises(GateError, match="記録が合いません"):
        cmd_export(work, JOB, clock)


def test_cut_tail_no_longer_matches_the_evidence(work, clock):  # A11
    approved(work, clock)
    cmd_export(work, JOB, clock)
    write(work, lines(work)[:1])  # 承認と書き出しの行を消す。鎖そのものは合ったまま
    count, problems = cmd_verify_log(work)
    assert count == 1 and "承認が、記録にありません" in problems[0]


def test_broken_log_blocks_approval(work, clock):
    use(work)
    cmd_check(work, JOB, clock)
    log_path(work).write_bytes(b"{broken\n")
    with pytest.raises(GateError, match="記録が合いません"):
        cmd_approve(work, JOB, "店長", yes, clock)


def test_log_holds_no_article_or_source_text(work, clock):  # A12
    use(work, "bad-words")
    cmd_check(work, JOB, clock)
    approved(work, clock)
    cmd_export(work, JOB, clock)
    log = log_path(work).read_text(encoding="utf-8")
    for word in ("浴室", "リフォーム", "万円", "業界最安", "銭湯", "キャンペーン", "https://"):
        assert word not in log
    assert set(json.loads(l)["event"] for l in log.splitlines()) == {"checked", "approved", "exported"}


def test_new_job(work, clock):
    job = cmd_new(work, "2027-02-kitchen", clock)
    assert job.brief.is_file() and job.sources_dir.is_dir()
    assert [s.state for s in cmd_status(work)[0]] == ["承認待ち" if False else "下書き待ち", "下書き待ち"]
    with pytest.raises(GateError, match="もうあります"):
        cmd_new(work, "2027-02-kitchen", clock)


@pytest.mark.parametrize("bad", ["../x", "a/b", "A", "", "x" * 64, "-a", "a b", "é"])
def test_job_names_cannot_leave_the_folder(work, clock, bad):
    with pytest.raises(GateError, match="使えません"):
        cmd_new(work, bad, clock)
    with pytest.raises(GateError, match="使えません"):
        cmd_check(work, bad, clock)


def test_check_before_any_draft(work, clock):
    with pytest.raises(GateError, match="そろっていません"):
        cmd_check(work, JOB, clock)


def test_missing_rules_file(work, clock):
    (work / "rules.toml").unlink()
    with pytest.raises(GateError, match="決まりのファイルがありません"):
        cmd_status(work)


@pytest.mark.parametrize("old,new,msg", [
    ('approvers = ["店長"]', "approvers = []", "1人以上"),
    ("title_max = 32", 'title_max = "長め"', "整数"),
    ("body_min = 400", "body_min = 4000", "body_max より大きく"),
    ("[approval]", "[approval", "読めません"),
])
def test_broken_rules(work, clock, old, new, msg):
    p = work / "rules.toml"
    s = p.read_text(encoding="utf-8")
    assert old in s
    p.write_text(s.replace(old, new), encoding="utf-8")
    with pytest.raises(GateError, match=msg):
        cmd_status(work)
