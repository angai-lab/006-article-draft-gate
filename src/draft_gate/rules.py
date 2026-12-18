"""決まり(rules.toml)を読む。業務ごとの違いは、ここにだけ置く。"""
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .errors import GateError


@dataclass(frozen=True)
class Rules:
    approvers: tuple[str, ...]
    title_max: int
    body_min: int
    body_max: int
    required_headings: tuple[str, ...]
    banned_phrases: tuple[str, ...]
    allowed_hosts: tuple[str, ...]
    quote_min: int
    quote_max: int
    strong_phrases: tuple[str, ...]   # 直しで増えたら、資料に在ることを求める言い方(初、最大 など)
    known_words: tuple[str, ...]      # 直しで増えてよい語(資料に無くても止めない)
    raw: bytes  # 版のハッシュに入れる。決まりを変えたら、承認は効かなくなる


def _strs(table: dict, key: str, where: str) -> tuple[str, ...]:
    value = table.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise GateError(f"{where} の {key} は、文字の一覧で書いてください(例: {key} = [\"…\"])。")
    return tuple(value)


def _int(table: dict, key: str, default: int, where: str) -> int:
    value = table.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise GateError(f"{where} の {key} は、0 以上の整数で書いてください。")
    return value


def load_rules(path: Path) -> Rules:
    if not path.is_file():
        raise GateError(f"決まりのファイルがありません: {path}。sample-data/rules.toml を写して作ってください。")
    raw = path.read_bytes()
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise GateError(f"決まりのファイルを読めません: {path}({str(e)[:80]})。UTF-8 の TOML で書いてください。")
    approval = data.get("approval", {})
    article = data.get("article", {})
    if not isinstance(approval, dict) or not isinstance(article, dict):
        raise GateError(f"{path} の [approval] と [article] は、表の形で書いてください(sample-data/rules.toml を見本に)。")
    approvers = _strs(approval, "approvers", "[approval]")
    if not approvers:
        raise GateError(f"{path} の [approval] approvers に、承認する人の名前を1人以上書いてください。")
    rules = Rules(
        approvers=approvers,
        title_max=_int(article, "title_max", 40, "[article]"),
        body_min=_int(article, "body_min", 0, "[article]"),
        body_max=_int(article, "body_max", 20000, "[article]"),
        required_headings=_strs(article, "required_headings", "[article]"),
        banned_phrases=_strs(article, "banned_phrases", "[article]"),
        allowed_hosts=tuple(h.lower() for h in _strs(article, "allowed_hosts", "[article]")),
        quote_min=_int(article, "quote_min", 8, "[article]"),
        quote_max=_int(article, "quote_max", 200, "[article]"),
        strong_phrases=_strs(article, "strong_phrases", "[article]"),
        known_words=_strs(article, "known_words", "[article]"),
        raw=raw,
    )
    if rules.quote_min < 1:
        raise GateError(f"{path} の [article] quote_min は、1 以上で書いてください(空の一節は、根拠になりません)。")
    if rules.body_min > rules.body_max:
        raise GateError(f"{path} の body_min が body_max より大きくなっています。")
    return rules
