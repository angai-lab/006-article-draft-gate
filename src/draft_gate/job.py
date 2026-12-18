"""1本の記事(ジョブ)のファイルと、版のハッシュ。"""
import hashlib
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .errors import GateError
from .rules import Rules

_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
SOURCE_SUFFIXES = (".md", ".txt")


def check_id(job_id: str) -> str:
    # 名前をそのままフォルダの名前に使う。「..」や「/」で外のフォルダを指せないよう、字を絞る
    if not _ID.fullmatch(job_id):
        raise GateError(f"記事の名前「{job_id[:40]}」は使えません。英小文字・数字・ハイフンで、63字までにしてください(例: 2027-01-yokushitsu)。")
    return job_id


@dataclass(frozen=True)
class Job:
    work: Path
    id: str

    @property
    def dir(self) -> Path:
        return self.work / "jobs" / self.id

    @property
    def brief(self) -> Path:
        return self.dir / "brief.toml"

    @property
    def sources_dir(self) -> Path:
        return self.dir / "sources"

    @property
    def draft(self) -> Path:
        return self.dir / "draft.md"

    @property
    def claims(self) -> Path:
        return self.dir / "claims.json"

    @property
    def review(self) -> Path:
        return self.dir / "review.md"

    @property
    def out(self) -> Path:
        return self.dir / "out"

    @property
    def origin(self) -> Path:
        """取ってきた資料の出どころ(どのページを、いつ、どの中身で取ったか)。取る係のプログラムが書く。"""
        return self.dir / "origin.json"

    @property
    def prev_draft(self) -> Path:
        """直しを頼んだときの、直す前の下書き。直しで増えたものを照らす相手。"""
        return self.dir / "prev" / "draft.md"

    @property
    def prev_note(self) -> Path:
        """直しを頼んだ人の言葉。ここに在る語は、直しで増えてよい。"""
        return self.dir / "prev" / "note.md"

    def require(self) -> "Job":
        if not self.dir.is_dir():
            raise GateError(f"記事「{self.id}」のフォルダがありません: {self.dir}。先に draft-gate new {self.id} を実行してください。")
        return self

    def sources(self) -> dict[str, bytes]:
        """資料を名前の順で返す。隠しファイルと、文字でない形式は数えない。"""
        if not self.sources_dir.is_dir():
            return {}
        found = {}
        for p in sorted(self.sources_dir.iterdir()):
            if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in SOURCE_SUFFIXES:
                found[p.name] = p.read_bytes()
        return found

    def read_brief(self) -> dict:
        if not self.brief.is_file():
            raise GateError(f"企画のファイルがありません: {self.brief}。")
        try:
            return tomllib.loads(self.brief.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
            raise GateError(f"企画のファイルを読めません: {self.brief}({str(e)[:80]})。")


def list_jobs(work: Path) -> list[Job]:
    root = work / "jobs"
    if not root.is_dir():
        return []
    return [Job(work, p.name) for p in sorted(root.iterdir()) if p.is_dir() and _ID.fullmatch(p.name)]


def odd_folders(work: Path) -> list[str]:
    """jobs の中の、記事の名前の決まりに合わないフォルダ。黙って数えないと、置いたつもりの記事が一覧から消える。"""
    root = work / "jobs"
    if not root.is_dir():
        return []
    return [p.name for p in sorted(root.iterdir()) if p.is_dir() and not p.name.startswith(".") and not _ID.fullmatch(p.name)]


def bundle_hash(job: Job, rules: Rules, draft: bytes | None = None) -> str | None:
    """下書き・根拠・資料・決まりを1つにまとめたハッシュ。承認は、この値に付く。

    どれか1つでも変われば値が変わるので、「承認したあとで資料を差し替えた」も見つかる。
    下書きか根拠がまだ無ければ None。
    """
    if draft is None and not job.draft.is_file():
        return None
    if not job.claims.is_file():
        return None
    h = hashlib.sha256()

    def add(label: str, data: bytes) -> None:
        # 長さを先に入れる。ファイルの境目をずらして同じ並びを作る、という衝突を防ぐ
        h.update(f"{label}\0{len(data)}\0".encode("utf-8"))
        h.update(data)

    add("draft", job.draft.read_bytes() if draft is None else draft)
    add("claims", job.claims.read_bytes())
    add("rules", rules.raw)
    add("brief", job.brief.read_bytes() if job.brief.is_file() else b"")
    # 出どころと、直す前の版も、検査の結果を変える。在るときだけ入れる(無い記事の版は、前と同じ値のまま)
    for label, path in (("origin", job.origin), ("prev-draft", job.prev_draft), ("prev-note", job.prev_note)):
        if path.is_file():
            add(label, path.read_bytes())
    for name, data in job.sources().items():
        add("source:" + name, data)
    return h.hexdigest()
