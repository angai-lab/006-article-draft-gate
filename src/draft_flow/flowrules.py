"""回す係の決まり。rules.toml の [flow] と [research] を読む。"""
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from draft_gate.errors import GateError

# 自分の機械を指す名前。[research] allow_local = true のあいだだけ、http と好きなポートで開ける(見本とテスト用)
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
_HOST_NAME = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+")
# 名前の末尾が、だれでも取れる区切り(co.jp、com.au など)だけの書き方。その下の全部の会社を許すことになる
_SHARED = {"co", "ne", "or", "go", "ac", "ed", "gr", "lg", "ad", "com", "net", "org", "gov", "edu"}
# だれでも、その下に自分の名前を作れる所(おもなものだけ。全部は並べきれない)。ここを書くと、他人のページも開いてよいことになる
_OPEN = {"github.io", "gitlab.io", "blogspot.com", "appspot.com", "herokuapp.com", "amazonaws.com", "cloudfront.net", "vercel.app", "netlify.app",
         "pages.dev", "workers.dev", "web.app", "firebaseapp.com", "azurewebsites.net", "wordpress.com", "hatenablog.com", "wixsite.com"}
# コマンドとモデルの名前に使える字。「-」で始まる語は、AI への指定として読まれる(許しを飛ばす指定を、ここから足させない)
_WORD = re.compile(r"[A-Za-z0-9_./~][A-Za-z0-9_./~:@+\[\]-]*")


@dataclass(frozen=True)
class FlowRules:
    ai_command: tuple[str, ...]
    researcher_model: str
    writer_model: str
    ai_timeout: int
    max_rounds: int
    max_runs_per_day: int
    hosts: tuple[str, ...]
    allow_local: bool
    max_pages: int
    max_bytes: int
    fetch_timeout: int
    max_source_chars: int


def _int(table: dict, key: str, default: int, where: str, high: int, low: int = 1) -> int:
    value = table.get(key, default)
    # 上にも限りを置く。けたを打ちまちがえた数で、上限が無いのと同じになるのを防ぐ
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise GateError(f"rules.toml の {where} {key} は、{low} から {high} までの整数で書いてください。")
    return value


def _word(value: str, key: str) -> str:
    if not _WORD.fullmatch(value):
        raise GateError(f"rules.toml の [flow] {key} の「{value[:40]}」は、使えません。コマンドやモデルの名前だけを書いてください(「-」で始まる指定や、空白・記号は書けません)。")
    return value


def _strs(table: dict, key: str, default: list[str], where: str) -> tuple[str, ...]:
    value = table.get(key, default)
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise GateError(f"rules.toml の {where} {key} は、文字の一覧で書いてください。")
    return tuple(value)


def _str(table: dict, key: str, default: str, where: str) -> str:
    value = table.get(key, default)
    if not isinstance(value, str) or not value:
        raise GateError(f"rules.toml の {where} {key} は、文字で書いてください。")
    return value


def load_flow_rules(path: Path) -> FlowRules:
    if not path.is_file():
        raise GateError(f"決まりのファイルがありません: {path}。sample-data/rules.toml を写して作ってください。")
    try:
        data = tomllib.loads(path.read_bytes().decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise GateError(f"決まりのファイルを読めません: {path}({str(e)[:80]})。")
    flow, research = data.get("flow", {}), data.get("research", {})
    if not isinstance(flow, dict) or not isinstance(research, dict):
        raise GateError(f"{path} の [flow] と [research] は、表の形で書いてください。")
    allow_local = research.get("allow_local", False)
    if not isinstance(allow_local, bool):
        raise GateError("rules.toml の [research] allow_local は、true か false で書いてください。")
    hosts = tuple(h.lower() for h in _strs(research, "hosts", [], "[research]"))
    for h in hosts:
        if h in LOCAL_HOSTS:
            if not allow_local:
                raise GateError(f"rules.toml の [research] hosts の「{h}」は、自分の機械です。見本で試すときだけ、allow_local = true と合わせて書いてください。")
            continue
        if allow_local:
            # 自分の機械を許しているあいだは、外の先を書かせない。外のページからの転送で、自分の機械の好きなポートに届いてしまう
            raise GateError(f"rules.toml の [research] allow_local = true のあいだは、hosts に自分の機械(127.0.0.1 など)だけを書けます。「{h[:60]}」を開くなら、allow_local を false にしてください。")
        labels = h.split(".")
        if not _HOST_NAME.fullmatch(h) or (len(labels) == 2 and labels[0] in _SHARED) or any(h == o or h.endswith("." + o) and o == "amazonaws.com" for o in _OPEN):
            raise GateError(
                f"rules.toml の [research] hosts の「{h[:60]}」は、使えません。発表元の名前だけを書いてください(例: \"example.co.jp\")。"
                "https:// や、ポート、* や、前後の点は書きません。「jp」「co.jp」「github.io」のような、広すぎる名前も書けません。"
            )
    command = _strs(flow, "ai_command", ["claude"], "[flow]")
    if len(command) != 1:
        raise GateError("rules.toml の [flow] ai_command は、コマンドの名前を1つだけ書いてください(例: [\"claude\"])。指定は、このプログラムが付けます。")
    _word(command[0], "ai_command")
    return FlowRules(
        ai_command=command,
        researcher_model=_word(_str(flow, "researcher_model", "sonnet", "[flow]"), "researcher_model"),
        writer_model=_word(_str(flow, "writer_model", "sonnet", "[flow]"), "writer_model"),
        ai_timeout=_int(flow, "ai_timeout_sec", 600, "[flow]", 3600),
        max_rounds=_int(flow, "max_rounds", 3, "[flow]", 10),
        max_runs_per_day=_int(flow, "max_runs_per_day", 3, "[flow]", 100),
        hosts=hosts,
        allow_local=allow_local,
        max_pages=_int(research, "max_pages", 3, "[research]", 20),
        max_bytes=_int(research, "max_bytes", 2_000_000, "[research]", 20_000_000),
        fetch_timeout=_int(research, "timeout_sec", 20, "[research]", 120),
        max_source_chars=_int(flow, "max_source_chars", 60_000, "[flow]", 1_000_000),
    )
