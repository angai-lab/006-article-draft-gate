"""人が承認の前に読む紙(review.md)。本文の文と、根拠の一節を並べる。"""
from .checks import Result
from .job import Job


def _cell(text: str) -> str:
    return text.replace("|", "｜").replace("\n", " ").strip()


def build_review(job: Job, result: Result, bundle: str) -> str:
    out = [
        f"# 見比べる紙: {job.id}",
        "",
        f"- 題: {result.title}",
        f"- 本文: {result.body_chars} 字",
        f"- 版: {bundle[:12]}",
        f"- 資料: {'、'.join(job.sources()) or '(なし)'}",
        "",
    ]
    if result.origin:
        out += ["## 取ってきた資料の出どころ", "", "プログラムが自分で開いて取ったページです。一節が在ることは確かめましたが、**そのページを信じてよいか**は、人が開いて確かめます。", ""]
        out += [f"- {_cell(name)} ← {_cell(url)}" for name, url in result.origin]
        out += [""]
    if job.prev_draft.is_file():
        out += ["## 直しで増えた名前と強い言い方", "", "直す前の版に無かった語です。資料か、直しの頼みに在ることは確かめました。頼んだ直しの範囲に収まっているかを見ます。", ""]
        out += [f"- {_cell(w)}" for w in result.added] or ["- (ありません)"]
        out += [""]
    out += [
        "プログラムが確かめたのは「一節が資料にそのまま在ること」と「数が一節の中に在ること」までです。",
        "**一節が、本文の言っていることを本当に支えているか**は、下の表で人が確かめます。",
        "",
        "## 根拠のある文",
        "",
        "| 行 | 本文の文 | 資料 | 資料の一節 |",
        "|---|---|---|---|",
    ]
    plain = []
    for s in result.sentences:
        if s.heading:
            continue
        if not s.marks:
            plain.append(s)
            continue
        for m in s.marks:
            c = result.claims[m]
            out.append(f"| {s.line} | {_cell(s.text)} | {_cell(c['source'])} | {_cell(c['quote'])} |")
    out += [
        "",
        "## 題と見出し",
        "",
        "題と見出しには、根拠の印が付きません。数や言い切りがあれば、本文の根拠と合っているかを見ます。",
        "",
    ]
    out += [f"- {s.line}行目: {s.text}" for s in result.sentences if s.heading]
    out += [
        "",
        "## 根拠の印のない文",
        "",
        "つなぎの文や、考えを述べた文です。事実を言い切っている文が混ざっていないかを見ます。",
        "",
    ]
    out += [f"- {s.line}行目: {s.text}" for s in plain] or ["- (ありません)"]
    out += [
        "",
        "## 読んだあと",
        "",
        "- 直すところがある → 直す点を AI に伝える。下書きが変わると、版が変わり、この紙も作りなおしになります",
        f"- このまま出してよい → 端末で `draft-gate approve {job.id} --by あなたの名前` を、自分で打ちます",
        "",
    ]
    return "\n".join(out)
