"""記録(log.jsonl)。追記だけ。各行が前の行のハッシュを持つので、途中の書きかえ・削除・差し込みは検算で分かる。

記事の文と資料の文は入れない。入るのは、記事の名前・版のハッシュ・結果の数・承認した人の名前・時刻。
"""
import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

from .errors import GateError

GENESIS = "0" * 64
# 行の種類ごとに、後の処理が当てにする項目。欠けた行は、鎖がつながっていても受けない
_NEEDS = {"approved": ("by",), "exported": ("version", "article_sha256")}


@dataclass(frozen=True)
class Entry:
    seq: int
    at: str
    job: str
    event: str
    bundle: str | None
    data: dict
    line_hash: str  # この行そのもののハッシュ。証跡(evidence.json)から指すのに使う


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def read_log(path: Path) -> list[Entry]:
    """読みながら鎖を確かめる。合わなければ、どの行かを添えて止める。"""
    if not path.exists():
        return []
    entries: list[Entry] = []
    prev = GENESIS
    for no, raw in enumerate(path.read_bytes().split(b"\n"), 1):
        if not raw:
            continue
        try:
            rec = json.loads(raw.decode("utf-8"))
            ok = (
                isinstance(rec, dict)
                and rec["seq"] == len(entries) + 1
                and rec["prev"] == prev
                and isinstance(rec["job"], str)
                and isinstance(rec["event"], str)
                and isinstance(rec["data"], dict)
                and type(rec["seq"]) is int
                and (rec.get("bundle") is None or isinstance(rec["bundle"], str))
                and all(k in rec["data"] for k in _NEEDS.get(rec["event"], ()))
            )
        except (UnicodeDecodeError, ValueError, KeyError, TypeError, RecursionError):
            ok = False
        if not ok:
            raise GateError(
                f"記録が合いません: {path.name} の {no} 行目。この行か、その前の行が、書きかえられたか消されています。"
                "承認と書き出しは止めます。記録を控えから戻すか、責任者に知らせてください。"
            )
        prev = _hash(raw)
        entries.append(Entry(rec["seq"], rec.get("at", ""), rec["job"], rec["event"], rec.get("bundle"), rec["data"], prev))
    return entries


def append(path: Path, *, at: str, job: str, event: str, bundle: str | None, data: dict, guard=None) -> Entry:
    """guard を渡すと、書く直前に、いまの記録を渡して呼ぶ(錠の中)。「数えてから書く」を、1つの操作にするため。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    # 前の行を読んでから書くまでを、1つの操作にする。2つのコマンドが同時に書くと、同じ番号の行が2つできて鎖が切れる。
    # 錠は「先に作れた者が持つ」ファイル。標準の機能だけで、どの OS でも同じに動く
    lock = path.with_name(path.name + ".lock")
    deadline = time.monotonic() + 10
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            break
        except FileExistsError:
            if time.monotonic() > deadline:
                raise GateError(
                    f"記録に書けません。ほかのコマンドが書いている最中か、前の実行が途中で止まっています: {lock}。"
                    "ほかに動いているコマンドが無ければ、このファイルを消してから、やりなおしてください。"
                )
            time.sleep(0.05)
    try:
        entries = read_log(path)  # 壊れた記録の後ろには書き足さない
        if guard is not None:
            guard(entries)
        prev = entries[-1].line_hash if entries else GENESIS
        rec = {"seq": len(entries) + 1, "at": at, "job": job, "event": event, "bundle": bundle, "data": data, "prev": prev}
        raw = json.dumps(rec, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        # 末尾の改行が消えていたら(エディタで開いて保存した、など)、先に足す。前の行につなげて書くと、次から読めなくなる
        gap = b"\n" if path.exists() and path.stat().st_size and not path.read_bytes().endswith(b"\n") else b""
        with open(path, "ab") as f:
            f.write(gap + raw + b"\n")
            f.flush()
            os.fsync(f.fileno())
    finally:
        os.unlink(lock)
    return Entry(rec["seq"], at, job, event, bundle, data, _hash(raw))
