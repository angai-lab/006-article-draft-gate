"""回す流れ。調べる → 取って照らす → 書く → 関所に通す → だめなら理由を渡して直させる。

ここで終わるのは「承認待ち」まで。承認と書き出しは、しない(人が端末で打つ)。
"""
import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from draft_gate.checks import Result, _clean_hit, load_origin, read_text
from draft_gate.commands import STOP_NAME, Clock, Status, cmd_check, job_status, log_path, now, stopped
from draft_gate.errors import GateError, Refused
from draft_gate.fsutil import write_atomic
from draft_gate.job import Job, check_id
from draft_gate.rules import Rules, load_rules
from draft_gate.runlog import append, read_log
from draft_gate.textnorm import squeeze

from . import agents
from .fetch import FetchRefused, Resolver, Transport, fetch, show, system_resolve, system_transport
from .flowrules import FlowRules, load_flow_rules
from .prompts import researcher_prompt, writer_prompt

Ai = Callable[[str, str], str]
MAX_QUOTES = 8
MAX_NOTE = 2000
MAX_DRAFT = 200_000
_RETRY = ("timeout", "failed", "bad_answer")
MAX_CLAIMS = 300_000
# 大文字と小文字を区別しないファイルの置き場(macOS の既定)では、Web-01.txt と web-01.txt は同じファイル。名前は、区別せずに見る
_WEB_NAME = re.compile(r"web-([0-9]{1,6})\.txt", re.I)
_KANJI_DIGITS = "〇一二三四五六七八九十百千万億兆"
_DRAFT, _CLAIMS, _END = "=====DRAFT=====", "=====CLAIMS=====", "=====END====="


@dataclass
class Research:
    saved: list[tuple[str, str, int]] = field(default_factory=list)   # (資料の名前, 先, 残した一節の数)
    refused: list[tuple[str, str]] = field(default_factory=list)      # (分類, 理由)
    kept: int = 0
    dropped: int = 0
    asked: int = 0


@dataclass
class Outcome:
    status: Status
    result: Result
    rounds: int
    research: Research | None
    history: list[list[str]] = field(default_factory=list)   # 回ごとの、検査で止まった理由(通った回は空)
    restored: bool = False   # 直しが通らず、頼む前の版に戻した


def _open(work: Path, job_id: str) -> tuple[Rules, FlowRules, Job, list]:
    rules = load_rules(work / "rules.toml")
    flow = load_flow_rules(work / "rules.toml")
    job = Job(work, check_id(job_id)).require()
    return rules, flow, job, read_log(log_path(work))


def _stop_check(work: Path) -> None:
    # 始めるときだけでなく、ページを開く前と、AI を呼ぶ前にも見る。回っている途中で置いても、次の一歩で止まる
    if stopped(work):
        raise Refused(f"止めるスイッチが入っています: {work / STOP_NAME}。回しません。動かしてよくなったら、このファイルを消してください。")


def _guard(work: Path, flow: FlowRules, entries: list, today: str) -> None:
    _stop_check(work)
    used = sum(1 for e in entries if e.event == "run_started" and e.at[:10] == today)
    if used >= flow.max_runs_per_day:
        raise Refused(f"今日は、もう {used} 回 回しました(上限は rules.toml の [flow] max_runs_per_day = {flow.max_runs_per_day})。あした回すか、上限を人が見なおしてください。")


def _start(work: Path, flow: FlowRules, job: Job, clock: Clock, mode: str) -> None:
    """回しはじめを記録する。回数を数えるのと書くのを、記録の錠の中で1つの操作にする(同時に始めた2つが、どちらも上限の内と数えないように)。"""
    at = clock()
    append(log_path(work), at=at, job=job.id, event="run_started", bundle=None, data={"mode": mode},
           guard=lambda entries: _guard(work, flow, entries, at[:10]))


def unfinished(work: Path, job_id: str) -> bool:
    """前の回が、終わりの行を書かずに終わっているか(強制終了、電源が切れた、など)。記録から、その場で見る。"""
    last = ""
    for e in read_log(log_path(work)):
        if e.job == job_id and e.event in ("run_started", "run_finished"):
            last = e.event
    return last == "run_started"


def _ask(ai: Ai, role: str, prompt: str, parse: Callable[[str], object], work: Path):
    """AI に頼み、答えを決まった形に読む。一時的な失敗は、1回だけやりなおす。ログイン切れなど、待っても直らないものは、すぐ返す。"""
    for attempt in (1, 2):
        _stop_check(work)   # やりなおしの前にも見る。止めるスイッチを置いたあとで、もう1回 AI を動かさない
        try:
            return parse(ai(role, prompt))
        except agents.AgentError as e:
            if e.kind not in _RETRY or attempt == 2:
                raise


def _parse_research(text: str) -> list[dict]:
    start = text.find("{")
    try:
        data, _ = json.JSONDecoder().raw_decode(text[start:]) if start >= 0 else (None, 0)
        pages = data["pages"]
        ok = isinstance(pages, list) and all(
            isinstance(p, dict) and isinstance(p.get("url"), str)
            and isinstance(p.get("quotes"), list) and all(isinstance(q, str) for q in p["quotes"])
            for p in pages
        )
    except (ValueError, KeyError, TypeError, RecursionError):
        ok, pages = False, []
    if not ok:
        raise agents.AgentError("bad_answer", '調べる係の答えが、決まった形({"pages": [{"url": …, "quotes": […]}]})ではありませんでした。')
    return pages


def _parse_writer(text: str) -> tuple[str, dict]:
    a, b, c = text.find(_DRAFT), text.find(_CLAIMS), text.rfind(_END)
    try:
        if not (0 <= a < b < c):
            raise ValueError
        draft = text[a + len(_DRAFT):b].strip("\n") + "\n"
        raw = text[b + len(_CLAIMS):c]
        claims = json.loads(raw)
        if not draft.strip() or len(draft) > MAX_DRAFT or len(raw) > MAX_CLAIMS or not isinstance(claims, dict) or not isinstance(claims.get("claims"), list):
            raise ValueError
        # 残すのは、根拠の一覧だけ。1件は、字か数だけの平たい形。深い入れ子は、書き出すと何倍にもふくらむ
        flat = (str, int, float, bool, type(None))
        if not all(isinstance(i, dict) and all(isinstance(v, flat) for v in i.values()) for i in claims["claims"]):
            raise ValueError
        # 制御の字(端末の表示を書きかえる字)が在る答えは、受けない。この字は、検査の理由の文として画面に出る
        for i in claims["claims"]:
            for v in (*i.keys(), *i.values()):
                if isinstance(v, str) and any(unicodedata.category(ch)[0] == "C" and ch not in "\n\t" for ch in v):
                    raise ValueError
        claims = {"claims": claims["claims"]}
        (draft + json.dumps(claims, ensure_ascii=False)).encode("utf-8")   # 字として書けない符号(片割れのサロゲート)が在れば、ここで落ちる
    except (ValueError, RecursionError):
        raise agents.AgentError("bad_answer", "書く係の答えが、決まった形(DRAFT と CLAIMS の区切り)ではありませんでした。")
    return draft, claims


def _research(work: Path, job_id: str, *, answer: str | None = None, ai: Ai | None = None,
             transport: Transport = system_transport, resolve: Resolver = system_resolve, clock: Clock = now) -> Research:
    """調べる係の答えを受け取り、ページを自分で開いて、在った一節だけを資料として残す。

    answer を渡すと、AI を呼ばずに、その答えを使う(見本で試すとき・やりなおすとき)。
    """
    rules, flow, job, entries = _open(work, job_id)
    _stop_check(work)
    _research_preflight(job, flow)
    ai = ai or (lambda role, prompt: agents.call(flow, role, prompt))
    pages, _ = load_origin(job)
    if answer is None:
        prompt = researcher_prompt(job.brief.read_text(encoding="utf-8"), flow.hosts, flow.max_pages, rules.quote_min, rules.quote_max)
        asked = _ask(ai, "researcher", prompt, _parse_research, work)
    else:
        asked = _parse_research(answer)
    known = {p["url"] for p in pages}
    out = Research(asked=len(asked))
    # 番号は、出どころの一覧と、いま在るファイルの両方から決める。人が置いた web-01.txt を、黙って上書きしない
    taken = [p["name"] for p in pages] + ([f.name for f in job.sources_dir.iterdir()] if job.sources_dir.is_dir() else [])
    whole = lambda text, i, j: _whole_at(text, i, j)
    next_no = max((int(m.group(1)) for m in map(_WEB_NAME.fullmatch, taken) if m), default=0) + 1
    for item in asked[:flow.max_pages]:
        url = item["url"].strip()
        _stop_check(work)
        if url in known:
            out.refused.append(("dup", f"もう取ってあります: {show(url)}"))
            continue
        try:
            page = fetch(url, flow, transport, resolve)
        except FetchRefused as e:
            out.refused.append((e.kind, str(e)))
            continue
        if page.url in known:
            out.refused.append(("dup", f"もう取ってあります: {show(page.url)}"))
            continue
        text = squeeze(page.text)
        kept = []
        for q in item["quotes"][:MAX_QUOTES]:
            # 残すのは、1行にそろえて、制御の字を外した形。改行つきの一節で、書く係への材料の区切りを偽らせない
            q = " ".join("".join(ch for ch in q[:rules.quote_max * 4] if unicodedata.category(ch)[0] != "C" or ch in "\n\t").split())
            sq = squeeze(q)
            # AI が写したと言う一節を、取ったページと照らす。在ったものだけを、書く係に渡す
            if rules.quote_min <= len(sq) <= rules.quote_max and len(q) <= rules.quote_max * 2 and _clean_hit(text, sq, whole) and q not in kept:
                kept.append(q)
            else:
                out.dropped += 1
        out.dropped += max(0, len(item["quotes"]) - MAX_QUOTES)
        if not kept:
            out.refused.append(("no_quote", f"ページに、言われた一節が1つも在りませんでした: {show(page.url)}"))
            continue
        name = f"web-{next_no:02d}.txt"
        next_no += 1
        data = page.text.encode("utf-8")
        write_atomic(job.sources_dir / name, data)
        pages.append({"name": name, "url": page.url, "sha256": hashlib.sha256(data).hexdigest(),
                      "page_sha256": page.sha256, "fetched_at": clock(), "quotes": kept})
        # 出どころの一覧は、1ページごとに書く。途中で止まっても、「取ったのに、一覧に無い資料」を残さない
        write_atomic(job.origin, (json.dumps({"pages": pages}, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        known.add(page.url)
        out.saved.append((name, page.url, len(kept)))
        out.kept += len(kept)
    if len(asked) > flow.max_pages:
        out.refused.append(("over", f"ページは {flow.max_pages} つまでです。残りの {len(asked) - flow.max_pages} つは開いていません。"))
    kinds: dict[str, int] = {}
    for kind, _ in out.refused:
        kinds[kind] = kinds.get(kind, 0) + 1
    # 記録に入れるのは数だけ。先の名前も、一節も入れない
    append(log_path(work), at=clock(), job=job.id, event="researched", bundle=None,
           data={"asked": out.asked, "saved": len(out.saved), "kept": out.kept, "dropped": out.dropped, "refused": kinds})
    return out


def research(work: Path, job_id: str, *, answer: str | None = None, ai: Ai | None = None,
             transport: Transport = system_transport, resolve: Resolver = system_resolve, clock: Clock = now) -> Research:
    """調べる所だけを回す。これも、1日の回数に数える(調べる係の AI と、外への取得を、上限の外に置かない)。"""
    _, flow, job, entries = _open(work, job_id)
    _guard(work, flow, entries, clock()[:10])
    _research_preflight(job, flow)
    _start(work, flow, job, clock, "research")
    try:
        out = _research(work, job_id, answer=answer, ai=ai, transport=transport, resolve=resolve, clock=clock)
    except BaseException as e:
        _finish(work, job, clock, result="error", kind=_kind(e))
        raise
    _finish(work, job, clock, result="pass" if out.saved else "fail")
    return out


def _research_preflight(job: Job, flow: FlowRules) -> None:
    """調べる前に、入力のまちがいを見つける。回数に数える前に呼ぶ。"""
    if not flow.hosts:
        raise GateError("開いてよい先が、決まりにありません。rules.toml の [research] hosts に、発表元の名前を書いてください。")
    _, problem = load_origin(job)
    if problem:
        raise GateError(problem)
    _text(job.brief)


def _whole_at(text: str, i: int, j: int) -> bool:
    """この出現が、漢数字で書いた数の途中から切り出したものでないか(「百二十万円」から「二十万円」を取らせない)。"""
    before, after = text[i - 1:i] if i else "", text[j:j + 1]
    return not (before and before in _KANJI_DIGITS and text[i] in _KANJI_DIGITS) and not (after and after in _KANJI_DIGITS and text[j - 1] in _KANJI_DIGITS)


def _whole_number(text: str, quote: str) -> bool:
    at = text.find(quote) if quote else -1
    while at >= 0:
        if _whole_at(text, at, at + len(quote)):
            return True
        at = text.find(quote, at + 1)
    return False


def _safe(text: str) -> str:
    # 材料の区切りと同じ記号を、材料の中では別の字にする。資料の中の文が、区切りを閉じて「人からの頼み」を装うのを防ぐ
    return text.replace("<<<", "＜＜＜").replace(">>>", "＞＞＞")


def _text(path: Path) -> str:
    try:
        return read_text(path.read_bytes())
    except UnicodeDecodeError:
        raise GateError(f"読めないファイルが在ります: {path}。文字コードを UTF-8 にして、保存しなおしてください。")


def _settings(rules: Rules) -> str:
    return "\n".join([
        f"- 題の長さ: {rules.title_max} 字まで(見出しも同じ)",
        f"- 本文の長さ: {rules.body_min}〜{rules.body_max} 字",
        f"- かならず入れる見出し(この字のまま): {'、'.join(rules.required_headings) or '(なし)'}",
        f"- 使わない語: {'、'.join(rules.banned_phrases) or '(なし)'}",
        f"- 載せてよいリンク先: {'、'.join(rules.allowed_hosts) or '(なし。リンクを書かない)'}",
        f"- 根拠の一節の長さ: {rules.quote_min}〜{rules.quote_max} 字",
    ])


def _materials(job: Job, flow: FlowRules) -> str:
    pages, _ = load_origin(job)
    fetched = {p["name"]: p for p in pages}
    blocks, total = [], 0
    for name, data in job.sources().items():
        if name not in fetched and _WEB_NAME.fullmatch(name):
            # 取ってきた資料の名前なのに、出どころの一覧に無い。確かめていないページの全文を、書く係に渡さない
            raise GateError(f"資料「{name}」は、取ってきた資料の名前(web-番号.txt)ですが、出どころの一覧にありません。人が置いた資料なら、別の名前にしてください。そうでなければ、消してください。")
        if name in fetched:
            # 取ってきたページは、確かめた一節だけを渡す。ページの全文(広告、他の話、紛れた指示)を、書く係に見せない
            quotes = [q for q in fetched[name].get("quotes", []) if isinstance(q, str)]
            body = "\n".join(f"- 「{_safe(' '.join(q.split()))}」" for q in quotes)
            blocks.append(f"## 資料の名前: {name}(出どころ: {fetched[name]['url']} 。このページから、確かめた一節だけ)\n{body}")
        else:
            try:
                text = read_text(data)
            except UnicodeDecodeError:
                raise GateError(f"資料「{name}」を読めません。文字コードを UTF-8 にして、保存しなおしてください。")
            total += len(text)
            blocks.append(f"## 資料の名前: {name}(全文)\n<<<\n{_safe(text.strip())}\n>>>")
    if total > flow.max_source_chars:
        raise GateError(f"資料が長すぎます(合わせて {total} 字。上限は [flow] max_source_chars = {flow.max_source_chars})。この記事に要る資料だけに、絞ってください。")
    if not blocks:
        raise GateError(f"資料が1つもありません。{job.sources_dir} に資料を置くか、[research] hosts を決めて、取りに行かせてください。")
    return "\n\n".join(blocks)


def _write_loop(work: Path, job: Job, rules: Rules, flow: FlowRules, ai: Ai, clock: Clock, *, note: str, first_findings: str,
                prepare: Callable[[], None] | None = None) -> tuple[Status, Result, int, list[list[str]]]:
    findings = first_findings
    status = result = None
    history: list[list[str]] = []
    for round_no in range(1, flow.max_rounds + 1):
        _stop_check(work)
        previous = _text(job.draft) if job.draft.is_file() else ""
        claims = _text(job.claims)[:MAX_CLAIMS] if job.claims.is_file() else ""
        prompt = writer_prompt(settings=_settings(rules), brief=_text(job.brief), materials=_materials(job, flow),
                               previous=_safe(previous), claims=_safe(claims) if previous else "", findings=findings, note=_safe(note))
        draft, claims_obj = _ask(ai, "writer", prompt, _parse_writer, work)
        if prepare is not None:
            # 直す前の版を取っておくのは、答えを受け取ってから。AI を待つあいだ(長い)は、ファイルを頼む前のままにしておく
            prepare()
            prepare = None
        # AI が返したのは文字だけ。ファイルに書くのは、このプログラム。書く先は、下書きと根拠の一覧の2つに限る
        write_atomic(job.draft, draft.encode("utf-8"))
        write_atomic(job.claims, (json.dumps(claims_obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        append(log_path(work), at=clock(), job=job.id, event="written", bundle=None, data={"round": round_no})
        status, result = cmd_check(work, job.id, clock)
        history.append([f.render() for f in result.findings])
        if result.ok:
            return status, result, round_no, history
        findings = "\n".join(f.render() for f in result.findings[:40])
    return status, result, flow.max_rounds, history


def _finish(work: Path, job: Job, clock: Clock, **data) -> None:
    append(log_path(work), at=clock(), job=job.id, event="run_finished", bundle=None, data=data)


def run(work: Path, job_id: str, *, do_research: bool = True, ai: Ai | None = None,
        transport: Transport = system_transport, resolve: Resolver = system_resolve, clock: Clock = now) -> Outcome:
    """1本を、承認待ちまで進める。"""
    rules, flow, job, entries = _open(work, job_id)
    _guard(work, flow, entries, clock()[:10])
    status, result = job_status(job, rules, entries)
    if result is not None and result.ok:
        raise Refused(f"記事「{job_id}」は、もう検査に通っています({status.state})。直すなら draft-flow revise {job_id} --note \"直してほしいこと\"。")
    brief = job.read_brief()
    if not str(brief.get("title_idea", "")).strip():
        raise GateError(f"企画が書かれていません: {job.brief}。題の案(title_idea)から書いてください。")
    ai = ai or (lambda role, prompt: agents.call(flow, role, prompt))
    _preflight(job, flow, need_sources=not (do_research and flow.hosts and result is None))
    if do_research and flow.hosts and result is None:
        _research_preflight(job, flow)
    _start(work, flow, job, clock, "new")
    try:
        found = None
        if do_research and flow.hosts and result is None:
            found = _research(work, job_id, ai=ai, transport=transport, resolve=resolve, clock=clock)
        note = _text(job.prev_note) if job.prev_note.is_file() else ""
        first = "\n".join(f.render() for f in result.findings[:40]) if result is not None else ""
        status, result, rounds, history = _write_loop(work, job, rules, flow, ai, clock, note=note, first_findings=first)
    except BaseException as e:
        _finish(work, job, clock, result="error", kind=_kind(e))
        raise
    _finish(work, job, clock, result="pass" if result.ok else "fail", rounds=rounds)
    return Outcome(status, result, rounds, found, history)


def _kind(e: BaseException) -> str:
    if isinstance(e, agents.AgentError):
        return e.kind
    if isinstance(e, Refused):
        return "stopped"
    return "input" if isinstance(e, GateError) else "internal"


def _preflight(job: Job, flow: FlowRules, *, need_sources: bool) -> None:
    """回数に数える前に、読めないファイルを見つける。入力のまちがいで、1日の回数を使わせない。"""
    for path in (job.brief, job.draft, job.claims, job.prev_draft, job.prev_note):
        if path.is_file():
            _text(path)
    if need_sources or job.sources():
        _materials(job, flow)


def revise(work: Path, job_id: str, note: str, *, ai: Ai | None = None, clock: Clock = now) -> Outcome:
    """人の頼みで直す。直す前の版と頼みの言葉を取っておき、直しで増えた名前と強い言い方を、関所で照らす。

    通らなかった直しは、残さない。下書き・根拠・直す前の版を、頼む前の中身に戻す(承認済みだった版は、承認済みのまま)。
    """
    rules, flow, job, entries = _open(work, job_id)
    _guard(work, flow, entries, clock()[:10])
    if not job.draft.is_file() or not job.claims.is_file():
        raise Refused(f"記事「{job_id}」には、まだ下書きがありません。先に draft-flow run {job_id}。")
    note = note.strip()
    try:
        note.encode("utf-8")
    except UnicodeEncodeError:
        raise GateError("直しの頼みに、読めない字が在ります。書きなおしてください。")
    if not note or len(note) > MAX_NOTE:
        raise GateError(f"直しの頼みは、1字以上 {MAX_NOTE} 字までで書いてください。")
    ai = ai or (lambda role, prompt: agents.call(flow, role, prompt))
    _preflight(job, flow, need_sources=True)
    _, before = job_status(job, rules, entries)
    passing = before is not None and before.ok
    if not passing and not job.prev_draft.is_file():
        # 比べるもとにするのは、検査に通っている版だけ。通っていない下書きをもとにすると、止めた語が「前から在った」ことになる
        raise Refused(f"記事「{job_id}」の下書きは、まだ検査に通っていません。直しを頼めるのは、通った版だけです。先に draft-flow run {job_id} で、通してください。")
    kept = {p: (p.read_bytes() if p.is_file() else None) for p in (job.draft, job.claims, job.prev_draft, job.prev_note)}
    _start(work, flow, job, clock, "revise")

    def prepare() -> None:
        if passing:
            write_atomic(job.prev_draft, kept[job.draft])
            write_atomic(job.prev_note, (note + "\n").encode("utf-8"))
        else:
            old = _text(job.prev_note) if job.prev_note.is_file() else ""
            write_atomic(job.prev_note, (old.rstrip("\n") + "\n" + note + "\n").lstrip("\n").encode("utf-8"))

    def restore() -> None:
        for p, data in kept.items():
            if data is None:
                p.unlink(missing_ok=True)
            elif not p.is_file() or p.read_bytes() != data:
                write_atomic(p, data)
        try:
            cmd_check(work, job.id, clock)   # 見比べる紙を、戻した版のものに作りなおす
        except (GateError, OSError):
            pass   # ファイルは戻っている。紙を作りなおせない理由(決まりが読めない、など)は、次の check で出る

    try:
        try:
            status, result, rounds, history = _write_loop(work, job, rules, flow, ai, clock, note=note, first_findings="", prepare=prepare)
        except BaseException:
            restore()
            raise
        if not result.ok:
            failed = result
            restore()
            status, _ = job_status(job, rules, read_log(log_path(work)))
            result = failed
    except BaseException as e:
        # 戻す途中で別の失敗が起きても、終わりの行は、かならず書く
        _finish(work, job, clock, result="error", kind=_kind(e))
        raise
    _finish(work, job, clock, result="pass" if result.ok else "fail", rounds=rounds)
    return Outcome(status, result, rounds, None, history, restored=not result.ok)
