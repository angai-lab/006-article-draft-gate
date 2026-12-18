"""操作の中身。状態はファイルと記録から、その場で算出する(状態を書いたファイルを持たない)。"""
import hashlib
import json
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from . import __version__
from .checks import Result, read_text, run_checks
from .form import strip_marks
from .errors import GateError, Refused
from .fsutil import write_atomic
from .job import Job, bundle_hash, check_id, list_jobs, odd_folders
from .review import build_review
from .rules import Rules, load_rules
from .runlog import Entry, append, read_log

Clock = Callable[[], str]


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def log_path(work: Path) -> Path:
    return work / "log.jsonl"


STOP_NAME = "STOP"


def stopped(work: Path) -> bool:
    """止めるスイッチ。作業フォルダに STOP という名前のファイル(かフォルダ)が在るあいだ、外へ出る操作をしない。

    中身は見ない。置くだけで止まり、消すだけで戻る(急ぐときに、考えずに使えること)。
    """
    return (work / STOP_NAME).exists()


BRIEF_TEMPLATE = """# 企画。人が書きます。AI は、ここに書かれたことと sources の資料だけをもとに書きます。
title_idea = ""      # 題の案
reader = ""          # だれに向けて書くか
goal = ""            # 読んだ人に、何をしてほしいか
must_include = []    # かならず入れること
must_not = []        # 書かないこと
"""


def cmd_new(work: Path, job_id: str, clock: Clock = now) -> Job:
    load_rules(work / "rules.toml")  # 決まりが無い場所に、記事だけ作らせない
    job = Job(work, check_id(job_id))
    if job.dir.exists():
        raise GateError(f"記事「{job_id}」は、もうあります: {job.dir}。別の名前にしてください。")
    job.sources_dir.mkdir(parents=True)
    write_atomic(job.brief, BRIEF_TEMPLATE.encode("utf-8"))
    append(log_path(work), at=clock(), job=job.id, event="created", bundle=None, data={})
    return job


@dataclass
class Status:
    job: Job
    state: str
    bundle: str | None
    findings: int
    approval: Entry | None
    export: Entry | None
    note: str = ""


def _latest(entries: list[Entry], job: Job, event: str, bundle: str) -> Entry | None:
    hits = [e for e in entries if e.job == job.id and e.event == event and e.bundle == bundle]
    return hits[-1] if hits else None


def job_status(job: Job, rules: Rules, entries: list[Entry], draft: bytes | None = None) -> tuple[Status, Result | None]:
    """draft を渡すと、その中身で版を計算し、同じ中身を検査する(書き出しで、承認した中身そのものを出すため)。"""
    if draft is None and job.draft.is_file():
        draft = job.draft.read_bytes()   # 1回だけ読み、版の計算と検査に同じ中身を使う
    bundle = bundle_hash(job, rules, draft) if draft is not None else None
    if bundle is None:
        return Status(job, "下書き待ち", None, 0, None, None), None
    # 記録にある「検査に通った」を信じず、毎回その場で確かめなおす。確かめるのは速く、信じる理由がない
    result = run_checks(job, rules, draft)
    # 版の計算と検査は、資料と根拠を別々に読む。その間に差し替えられると、検査した中身と版がずれるので、読みなおして比べる
    if bundle_hash(job, rules, draft) != bundle:
        raise GateError("確かめている間に、資料か根拠のファイルが変わりました。もう一度、実行してください。")
    if not result.ok:
        return Status(job, "検査で不合格", bundle, len(result.findings), None, None), result
    approval = _latest(entries, job, "approved", bundle)
    if approval is None:
        return Status(job, "承認待ち", bundle, 0, None, None), result
    export = _latest(entries, job, "exported", bundle)
    if export is None:
        return Status(job, "承認済み", bundle, 0, approval, None), result
    article = job.out / f"v{export.data['version']}" / "article.md"
    if not article.is_file() or hashlib.sha256(article.read_bytes()).hexdigest() != export.data["article_sha256"]:
        return Status(job, "書き出し済み(要確認)", bundle, 0, approval, export, "書き出した記事が、消えたか書きかえられています"), result
    return Status(job, "書き出し済み", bundle, 0, approval, export), result


def cmd_check(work: Path, job_id: str, clock: Clock = now) -> tuple[Status, Result | None]:
    rules = load_rules(work / "rules.toml")
    job = Job(work, check_id(job_id)).require()
    entries = read_log(log_path(work))
    status, result = job_status(job, rules, entries)
    if result is None:
        raise GateError(f"記事「{job_id}」には、まだ下書き(draft.md)と根拠の一覧(claims.json)がそろっていません。")
    counts: dict[str, int] = {}
    for f in result.findings:
        counts[f.code] = counts.get(f.code, 0) + 1
    if result.ok:
        write_atomic(job.review, build_review(job, result, status.bundle).encode("utf-8"))
    elif job.review.exists():
        job.review.unlink()  # 通っていない版の紙を残さない。古い紙を読んで承認する、を防ぐ
    append(log_path(work), at=clock(), job=job.id, event="checked", bundle=status.bundle,
           data={"result": "pass" if result.ok else "fail", "findings": counts})
    return status, result


def cmd_approve(work: Path, job_id: str, by: str, confirm: Callable[[str], str], clock: Clock = now) -> Status:
    """承認。confirm は、人に確かめの入力を求める関数(端末でしか作られない)。"""
    rules = load_rules(work / "rules.toml")
    job = Job(work, check_id(job_id)).require()
    entries = read_log(log_path(work))
    if by not in rules.approvers:
        raise Refused(f"「{by[:40]}」は、決まり(rules.toml の approvers)に承認する人として書かれていません。")
    status, result = job_status(job, rules, entries)
    if status.state == "下書き待ち":
        raise Refused(f"記事「{job_id}」には、まだ下書きがありません。")
    if status.state == "検査で不合格":
        raise Refused(f"記事「{job_id}」は、検査に通っていません({status.findings} 件)。draft-gate check {job_id} で理由を見てください。")
    if status.approval is not None:
        return status
    # 紙は、いまの版から作ったものと1字も違わないこと。前の版の紙を読んで承認する、を防ぐ
    expected = build_review(job, result, status.bundle).encode("utf-8")
    if not job.review.is_file() or job.review.read_bytes() != expected:
        raise Refused(f"見比べる紙(review.md)が、いまの版のものではありません。draft-gate check {job_id} を実行して、紙を読みなおしてください。")
    prompt = (
        f"記事: {job.id}\n題: {result.title}\n版: {status.bundle[:12]}(本文 {result.body_chars} 字、根拠 {len(result.claims)} 件)\n"
        f"見比べる紙: {job.review}\n\nこの版を承認します。よければ、記事の名前「{job.id}」を打ってください: "
    )
    if confirm(prompt).strip() != job.id:
        raise Refused("記事の名前が合いませんでした。承認していません。")
    # 人が読んでいる間に、下書きや資料が差し替わっていないかを、書く直前にもう一度見る
    if bundle_hash(job, rules) != status.bundle:
        raise Refused("確かめている間に、下書きか資料が変わりました。承認していません。check からやりなおしてください。")
    entry = append(log_path(work), at=clock(), job=job.id, event="approved", bundle=status.bundle, data={"by": by})
    status.state, status.approval = "承認済み", entry
    return status


def cmd_export(work: Path, job_id: str, clock: Clock = now) -> tuple[Status, Path, bool]:
    rules = load_rules(work / "rules.toml")
    job = Job(work, check_id(job_id)).require()
    entries = read_log(log_path(work))
    if not job.draft.is_file():
        raise Refused(f"記事「{job_id}」には、まだ下書きがありません。")
    if stopped(work):
        raise Refused(f"止めるスイッチが入っています: {work / STOP_NAME}。書き出しません。出してよくなったら、このファイルを消してください。")
    # 下書きは、ここで1回だけ読む。版の計算・検査・書き出す本文を、同じ中身から作る。
    # 2回読むと、その間に差し替えられた文が、承認した版の名前で出てしまう
    draft = job.draft.read_bytes()
    status, result = job_status(job, rules, entries, draft)
    if status.state.startswith("書き出し済み"):
        if status.note:
            raise GateError(f"{status.note}: {job.out / ('v' + str(status.export.data['version']))}。フォルダを控えから戻すか、下書きを直して承認しなおしてください。")
        return status, job.out / f"v{status.export.data['version']}", False
    if status.state != "承認済み":
        raise Refused(f"記事「{job_id}」は「{status.state}」です。書き出せるのは、承認済みの版だけです。")
    version = 1 + len({e.bundle for e in entries if e.job == job.id and e.event == "exported"})
    dest = job.out / f"v{version}"
    if dest.exists():
        raise GateError(
            f"{dest} が、記録に無いのに在ります。上書きしません。前の書き出しが途中で止まったか、人が置いたものです。"
            "中を確かめて、別の場所に移すか消してから、もう一度 export を実行してください(承認はそのまま使えます)。"
        )
    # 入稿用は、根拠の印を外した本文。印は社内の確かめのためのもので、読者には見せない
    article = strip_marks(read_text(draft)).encode("utf-8")
    urls = dict(result.origin)
    evidence = {
        "tool": f"draft-gate {__version__}",
        "job": job.id,
        "version": version,
        "bundle": status.bundle,
        "title": result.title,
        "approved_by": status.approval.data["by"],
        "approved_at": status.approval.at,
        "approval_seq": status.approval.seq,
        "approval_line_sha256": status.approval.line_hash,
        "exported_at": clock(),
        "article_sha256": hashlib.sha256(article).hexdigest(),
        "claims": len(result.claims),
        "sources": [
            {"name": n, "sha256": hashlib.sha256(d).hexdigest(), **({"url": urls[n]} if n in urls else {})}
            for n, d in job.sources().items()
        ],
    }
    tmp = job.out / f".tmp-v{version}"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)
    write_atomic(tmp / "article.md", article)
    write_atomic(tmp / "evidence.json", (json.dumps(evidence, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    tmp.rename(dest)
    entry = append(log_path(work), at=evidence["exported_at"], job=job.id, event="exported", bundle=status.bundle,
                   data={"version": version, "article_sha256": evidence["article_sha256"]})
    status.state, status.export = "書き出し済み", entry
    return status, dest, True


def cmd_status(work: Path) -> tuple[list[Status], list[str]]:
    rules = load_rules(work / "rules.toml")
    entries = read_log(log_path(work))
    return [job_status(job, rules, entries)[0] for job in list_jobs(work)], odd_folders(work)


def cmd_verify_log(work: Path) -> tuple[int, list[str]]:
    """記録の鎖と、書き出しの証跡を照らす。記録の末尾だけを消した場合は、証跡と合わなくなるので分かる。"""
    if not work.is_dir():
        raise GateError(f"作業フォルダがありません: {work}。場所が違うときは draft-gate --work 場所 verify-log。")
    entries = read_log(log_path(work))
    by_seq = {e.seq: e for e in entries}
    # 書き出しの行(記録)にある、版の番号と記事のハッシュ。証跡のファイルだけを直しても、ここと合わなくなる
    exported = {(e.job, e.data["version"]): e for e in entries if e.event == "exported"}
    problems = []
    for job in list_jobs(work):
        if not job.out.is_dir():
            continue
        for vdir in sorted(p for p in job.out.iterdir() if p.is_dir() and p.name.startswith("v")):
            ev_path = vdir / "evidence.json"
            try:
                ev = json.loads(ev_path.read_text(encoding="utf-8"))
                e = by_seq.get(ev["approval_seq"])
                ok = (
                    e is not None and e.event == "approved" and e.job == job.id
                    and e.line_hash == ev["approval_line_sha256"] and e.bundle == ev["bundle"]
                )
                art = hashlib.sha256((vdir / "article.md").read_bytes()).hexdigest() == ev["article_sha256"]
                x = exported.get((job.id, int(vdir.name[1:]))) if vdir.name[1:].isdigit() else None
                logged = x is not None and x.bundle == ev["bundle"] and x.data["article_sha256"] == ev["article_sha256"]
            except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError, RecursionError):
                ok, art, logged = False, False, False
            if not ok:
                problems.append(f"{job.id}/{vdir.name}: 書き出しの証跡に当たる承認が、記録にありません。")
            elif not art:
                problems.append(f"{job.id}/{vdir.name}: 書き出した記事が、証跡と合いません(書きかえられています)。")
            elif not logged:
                problems.append(f"{job.id}/{vdir.name}: 記録にある書き出しと合いません(記録に無い版のフォルダか、記事と証跡が書きかえられています)。")
    return len(entries), problems
