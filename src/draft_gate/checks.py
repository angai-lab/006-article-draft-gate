"""下書きを、資料と決まりに照らす。AI は呼ばない。見るのは「資料に在るか」までで、正しいかは見ない。"""
import hashlib
import json
import re
import tomllib
from dataclasses import dataclass
import unicodedata
from urllib.parse import urlsplit

from .job import Job
from .rules import Rules
from .form import BULLET, HEADING, LINK, MAIL, MARK, URL, char_problems, form_problems, mark_problems, shown, strip_marks
from .textnorm import MAGNITUDE, has_number, norm, numbers, squeeze

_CLAIM_ID = re.compile(r"[A-Za-z0-9_-]{1,32}")
_END = "。！？!?"
# 文の終わりのすぐ後ろに付いた印は、その文のものとして数える(「…です。[^c1]」の書き方を許す)。
# かぎかっこの中の句点(「…です。」と話します)では切らない
_SENT = re.compile(rf"(?:[^{_END}]|[{_END}]+(?=[」』）)]))*(?:[{_END}]+(?:\[\^[A-Za-z0-9_-]+\])*|$)")
# 表示される文の中の、リンク先に見える字。半角にそろえた形で探す(全角で書いた https:// も拾う)
# 前の字は問わない(表示のしかたによっては、英字や記号のすぐ後ろの www. もリンクになる)。点が1つの「www.名前」も拾う
_BARE = re.compile(r"www\.[A-Za-z0-9-]+[A-Za-z0-9.-]*", re.I)
_SCHEME = re.compile(r"(?<!http)(?<!https)://", re.I)
_MAIL = MAIL
_HOST = re.compile(r"[a-z0-9.-]+(?::\d+)?")
# 漢数字で書いた量は、算用数字の検査をすり抜ける。量の単位が続くものだけを止める(「十分に」「一人で」は止めない)
_KD = "〇一二三四五六七八九十百千"
# 先頭は 一〜千 の字に限り、前に算用数字が無いこと(「80万円」の「万円」を漢数字と数えないため)。
# 「数千円」「何百万」のような、数をぼかした言い方は止めない(照らす相手の数が無い)
_KANJI_NUM = re.compile(
    rf"(?<![\d{_KD}万億兆数何幾第])[{_KD}][{_KD}万億兆]*"
    r"(?:円|日間|週間|か月|ヶ月|カ月|ケ月|年間|時間|割|倍|坪|畳|平米|パーセント|%|件|回|日(?![中月本曜目])|年(?![生度代中]))"
    rf"|(?<![\d{_KD}万億兆数何幾])[{_KD}]+[万億兆]"
)
# 量ではない決まった言い方
_KANJI_OK = ("人一倍", "四万十", "千円札", "百円ショップ", "百円均一", "一日", "一回", "一件", "一年", "一円", "二日酔い", "三日坊主", "三日月", "四日市", "十日町", "千日前", "百日紅", "笑止千万")


def read_text(data: bytes) -> str:
    """UTF-8 として読む。先頭の BOM は外し、改行は \\n にそろえる(メモ帳などの癖で止めないため)。"""
    return data.decode("utf-8-sig").replace("\r\n", "\n")


def _urls(text: str) -> list[str]:
    return [m.group(0).rstrip(".,;:!?") for m in URL.finditer(text)]


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


@dataclass(frozen=True)
class Finding:
    code: str
    line: int | None
    message: str

    def __post_init__(self):
        # 理由の文には、AI の答えや下書きの字が入る。端末の表示を書きかえる字(制御の字)は、ここで外す
        object.__setattr__(self, "message", "".join(ch if unicodedata.category(ch)[0] != "C" else " " for ch in self.message))

    def render(self) -> str:
        where = f"{self.line}行目" if self.line else "全体"
        return f"[{self.code}] {where}: {self.message}"


@dataclass(frozen=True)
class Sentence:
    line: int
    text: str  # 印を外した、表示される文(リンクは字に、太字は中身に)
    marks: tuple[str, ...]
    heading: bool


@dataclass
class Result:
    findings: list[Finding]
    title: str
    body_chars: int
    sentences: list[Sentence]
    claims: dict[str, dict]
    added: tuple[str, ...] = ()     # 直す前の版に無かった、名前と強い言い方(検査に通ったものも入る。紙に並べる)
    origin: tuple[tuple[str, str], ...] = ()   # (資料の名前, 取ってきた先)

    @property
    def ok(self) -> bool:
        return not self.findings


# 直しで増えたかを見る「名前」。英字で始まる語と、カタカナ3字以上の並び。漢字の名前は、形からは見分けられない(見ない)
_LATIN_WORD = re.compile(r"[A-Za-z][A-Za-z0-9+#.-]*[A-Za-z0-9+#]|[A-Za-z]{2,}")
_KATAKANA = re.compile(r"[ァ-ヴー]{3,}")


def names(text: str) -> list[str]:
    """文の中の、名前に見える語(出てきた順、重なりなし)。リンク先とメールアドレスの中は見ない。"""
    plain = norm(MAIL.sub(" ", URL.sub(" ", text)))
    found = [(m.start(), m.group(0)) for m in _LATIN_WORD.finditer(plain)]
    found += [(m.start(), m.group(0).strip("ー")) for m in _KATAKANA.finditer(plain)]
    out: list[str] = []
    for _, w in sorted(found):
        if len(w) >= 2 and w not in out:
            out.append(w)
    return out


_KATA_RUN = re.compile(r"[ァ-ヴー]+")
_KATA_SPLIT = re.compile(r"[ァ-ヴー]+(?:[・\s]+[ァ-ヴー]+)+")


def split_names(text: str, familiar: set[str]) -> list[str]:
    """中黒・空白・改行で短く切った、カタカナの名前(「ダイ・キン」)を、つなげた形で返す。

    切れはしのどれかが2字以下で、ほかの所に1語として出てこないときだけ拾う(「バス・トイレ」は拾わない)。
    """
    out: list[str] = []
    for m in _KATA_SPLIT.finditer(norm(MAIL.sub(" ", URL.sub(" ", text)))):
        pieces = re.split(r"[・\s]+", m.group(0))
        joined = "".join(pieces).strip("ー")
        if len(joined) >= 3 and any(len(p) < 3 and p not in familiar for p in pieces) and joined not in out:
            out.append(joined)
    return out


def _brief_text(job: Job) -> str:
    """企画のうち、「書いてよいこと」の側の字。書かないこと(must_not)と、コメント・項目の名前は入れない。"""
    if not job.brief.is_file():
        return ""
    try:
        data = tomllib.loads(read_text(job.brief.read_bytes()))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return ""
    found: list[str] = []

    def walk(v, depth=0):
        if isinstance(v, str):
            found.append(v)
        elif isinstance(v, list) and depth < 8:
            for i in v:
                walk(i, depth + 1)
        elif isinstance(v, dict) and depth < 8:
            for k, i in v.items():
                if k != "must_not":
                    walk(i, depth + 1)

    walk(data)
    return "\n".join(found)


def load_origin(job: Job) -> tuple[list[dict], str]:
    """出どころの一覧と、読めなかったときの理由。無ければ空。"""
    if not job.origin.is_file():
        return [], ""
    try:
        data = json.loads(read_text(job.origin.read_bytes()))
        items = data["pages"]
        ok = isinstance(items, list) and all(
            isinstance(i, dict) and all(isinstance(i.get(k), str) for k in ("name", "url", "sha256")) for i in items
        )
    except (UnicodeDecodeError, ValueError, KeyError, TypeError, RecursionError):
        ok, items = False, []
    if not ok:
        return [], "出どころの一覧(origin.json)を読めません。origin.json と、sources の web-番号.txt を消してから、取る係(draft-flow research)で、取りなおしてください。"
    return items, ""


def _clean_hit(source: str, quote: str, also=None) -> bool:
    """一節が、資料の中で「数の途中から」切られていない所に在るか。「120万円」から「20万円」を切り出させない。

    数のひとかたまり = 数字、数字にはさまれた小数点とコンマ、後ろに続く桁の語。その内側に、一節の端が来ていないこと。
    """
    digits = "0123456789"

    def joined(left: str, right: str, far_left: str, far_right: str) -> bool:
        # left と right が、同じ数のひとかたまりの中で、となり合っているか
        if not left or not right:
            return False
        if left in digits and right in digits + MAGNITUDE:
            return True
        if left in MAGNITUDE and right in MAGNITUDE + digits:
            return True
        if left in digits and right in ".," and far_right != "" and far_right in digits:
            return True
        if left in ".," and right in digits and far_left != "" and far_left in digits:
            return True
        return False

    if not quote:
        return False
    start = 0
    while True:
        i = source.find(quote, start)
        if i < 0:
            return False
        j = i + len(quote)
        head = joined(source[i - 1 : i] if i else "", quote[0], source[i - 2 : i - 1] if i >= 2 else "", quote[1:2])
        tail = joined(quote[-1], source[j : j + 1], quote[-2:-1], source[j + 1 : j + 2])
        # also は、同じ出現について、ほかに確かめたいこと(漢数字の途中でないか、など)。別々の出現で1つずつ通る、を許さない
        if not head and not tail and (also is None or also(source, i, j)):
            return True
        start = i + 1


def split_sentences(draft: str) -> list[Sentence]:
    out = []
    for no, raw in enumerate(draft.split("\n"), 1):
        line = raw.rstrip()   # 行の頭の全角の空白は、外さない(表示では、見出しにならない)
        if not line.strip():
            continue
        # 見出しは「# 」「## 」の形だけ。「#補修は5日」のような行は、ふつうの文として数を照らす
        heading = bool(HEADING.match(line))
        if heading:
            line = HEADING.sub("", line).strip()
        else:
            line = BULLET.sub("", line)
        line = shown(line)   # リンクは字に、太字は中身に。表示される形で、文に切る
        # URL の中の「?」で文を切らないよう、切る前に置き場に退避する
        urls = _urls(line)
        for i, u in enumerate(urls):
            line = line.replace(u, f"\ue000{chr(0xE100 + i)}\ue001", 1)
        for m in _SENT.finditer(line):
            seg = m.group(0).strip()
            if not seg:
                continue
            for i, u in enumerate(urls):
                seg = seg.replace(f"\ue000{chr(0xE100 + i)}\ue001", u)
            marks = tuple(MARK.findall(seg))
            text = strip_marks(seg).strip()
            if text or marks:
                out.append(Sentence(no, text, marks, heading))
    return out


def _load_claims(job: Job, findings: list[Finding]) -> dict[str, dict]:
    try:
        data = json.loads(read_text(job.claims.read_bytes()))
    except (UnicodeDecodeError, ValueError, RecursionError) as e:
        findings.append(Finding("C1", None, f"claims.json を読めません({str(e)[:60]})。UTF-8 の JSON で書きなおしてください。"))
        return {}
    items = data.get("claims") if isinstance(data, dict) else None
    if not isinstance(items, list):
        findings.append(Finding("C1", None, 'claims.json は {"claims": [ … ]} の形で書いてください。'))
        return {}
    claims: dict[str, dict] = {}
    for i, item in enumerate(items, 1):
        ok = (
            isinstance(item, dict)
            and all(isinstance(item.get(k), str) for k in ("id", "source", "quote"))
            and _CLAIM_ID.fullmatch(item["id"])
        )
        if not ok:
            findings.append(Finding("C1", None, f"claims.json の {i} 番目は、id・source・quote を文字で持つ形にしてください(id は英数字)。"))
            continue
        if item["id"] in claims:
            findings.append(Finding("C4", None, f"根拠の id「{item['id']}」が2回出ています。1つにしてください。"))
            continue
        claims[item["id"]] = item
    return claims


def run_checks(job: Job, rules: Rules, draft_bytes: bytes | None = None) -> Result:
    """draft_bytes を渡すと、ファイルを読みなおさずにその中身を検査する(版を計算した中身と、同じものを見るため)。"""
    findings: list[Finding] = []
    empty = Result(findings, "", 0, [], {})
    if draft_bytes is None and not job.draft.is_file():
        findings.append(Finding("C1", None, "下書き(draft.md)がありません。"))
        return empty
    if not job.claims.is_file():
        findings.append(Finding("C1", None, "根拠の一覧(claims.json)がありません。"))
        return empty
    try:
        draft = read_text(job.draft.read_bytes() if draft_bytes is None else draft_bytes)
    except UnicodeDecodeError:
        findings.append(Finding("C1", None, "draft.md を読めません。UTF-8 で保存しなおしてください。"))
        return empty

    sources: dict[str, str] = {}
    plain_sources: list[str] = []   # 空白を詰める前の形(語の切れ目を見るとき用)
    for name, data in job.sources().items():
        try:
            # ファイル名は NFC にそろえる(macOS で作ったファイル名は、濁点が別の字になっていることがある)
            sources[unicodedata.normalize("NFC", name)] = squeeze(read_text(data))
            plain_sources.append(norm(read_text(data)))
        except UnicodeDecodeError:
            findings.append(Finding("C1", None, f"資料「{name}」を読めません。UTF-8 で保存しなおしてください。"))
    if not job.sources():
        findings.append(Finding("C1", None, "資料が1つもありません。sources フォルダに、もとにする資料(.md か .txt)を置いてください。"))

    # 取ってきた資料は、取ったときの中身のままであること。あとから1文を足して根拠にする、を止める
    pages, problem = load_origin(job)
    if problem:
        findings.append(Finding("C1", None, problem))
    raw_sources = job.sources()
    for page in pages:
        data = raw_sources.get(page["name"])
        if data is None:
            findings.append(Finding("C1", None, f"取ってきた資料「{page['name'][:60]}」が、sources フォルダにありません。取りなおしてください。"))
        elif hashlib.sha256(data).hexdigest() != page["sha256"]:
            findings.append(Finding("C1", None, f"取ってきた資料「{page['name'][:60]}」が、取ったときの中身と違います。手で直さず、取りなおしてください。"))

    claims = _load_claims(job, findings)
    lines = draft.split("\n")
    sentences = split_sentences(draft)

    # C2 題と長さ
    first = next((i for i, l in enumerate(lines, 1) if l.strip()), None)
    title = ""
    if first is None:
        findings.append(Finding("C1", None, "下書きが空です。"))
        return Result(findings, "", 0, [], claims)
    if not lines[first - 1].startswith("# ") or not strip_marks(lines[first - 1][2:]).strip():
        findings.append(Finding("C2", first, "最初の行を「# 題」の形にしてください。"))
    else:
        title = strip_marks(lines[first - 1][2:]).strip()
        if len(title) > rules.title_max:
            findings.append(Finding("C2", first, f"題が {len(title)} 字あります。{rules.title_max} 字までにしてください。"))
    body = "".join(s.text for s in sentences if not (s.heading and s.line == first))
    body_chars = len(squeeze(body))
    if body_chars < rules.body_min:
        findings.append(Finding("C2", None, f"本文が {body_chars} 字です。{rules.body_min} 字以上にしてください。"))
    if body_chars > rules.body_max:
        findings.append(Finding("C2", None, f"本文が {body_chars} 字です。{rules.body_max} 字までにしてください。"))

    # C3 必須の見出し
    stripped = {l.strip() for l in lines}
    for h in rules.required_headings:
        if h not in stripped:
            findings.append(Finding("C3", None, f"決まりにある見出し「{h}」がありません。"))

    # C4 印と根拠の対応
    used: set[str] = set()
    for s in sentences:
        for m in s.marks:
            used.add(m)
            if m not in claims:
                findings.append(Finding("C4", s.line, f"印 [^{m}] に当たる根拠が、claims.json にありません。"))
            if s.heading:
                findings.append(Finding("C4", s.line, "題と見出しには、根拠の印を付けないでください(本文の文に付けます)。"))
    for cid in claims:
        if cid not in used:
            findings.append(Finding("C4", None, f"根拠「{cid}」が、本文のどこにも使われていません。消すか、本文に印を付けてください。"))

    # C5 一節が資料に在るか
    good: dict[str, str] = {}
    for cid, c in claims.items():
        src, quote = unicodedata.normalize("NFC", c["source"]), squeeze(c["quote"])
        if src not in sources:
            # 名前は sources フォルダの直下のファイル名とだけ照らす。「../」で外のファイルを指しても、ここで当たらない
            findings.append(Finding("C5", None, f"根拠「{cid}」の資料「{src[:60]}」が、sources フォルダにありません。"))
            continue
        if len(quote) < rules.quote_min:
            findings.append(Finding("C5", None, f"根拠「{cid}」の一節が短すぎます({len(quote)} 字)。{rules.quote_min} 字以上、資料からそのまま写してください。"))
            continue
        if len(quote) > rules.quote_max:
            findings.append(Finding("C5", None, f"根拠「{cid}」の一節が長すぎます({len(quote)} 字)。{rules.quote_max} 字までに絞ってください。"))
            continue
        if quote not in sources[src]:
            findings.append(Finding("C5", None, f"根拠「{cid}」の一節が、資料「{src}」に見つかりません。言いかえずに、そのまま写してください。"))
            continue
        if not _clean_hit(sources[src], quote):
            findings.append(Finding("C5", None, f"根拠「{cid}」の一節が、数の途中で切れています。数の頭から終わりまでを入れて、写してください。"))
            continue
        good[cid] = quote

    # C6 数は、その文の根拠の一節の中に。照らすのは、表示される文(s.text)
    for s in sentences:
        visible = norm(s.text)
        # リンク先とメールアドレスの中の数字は、量ではない。外すのは、もとの字で URL と認めたものだけ(全角で URL に見せた字は、数として数える)
        nums = numbers(norm(_MAIL.sub(" ", URL.sub(" ", s.text))))
        if s.heading:
            # 題と見出しには印を付けられないので、「その見出しの数が全部そろって入っている一節が、どれか1つ在ること」まで見る。
            # どの一節の数かは決められない(弱い検査)。見出しは、見比べる紙に並べて人が見る
            if nums and not any(all(has_number(q, n) for n in nums) for q in good.values()):
                findings.append(Finding("C6", s.line, f"題・見出しの数「{'・'.join(nums)}」がそろって入っている根拠の一節が、ありません。"))
            if s.line != first and len(s.text) > rules.title_max:
                findings.append(Finding("C2", s.line, f"見出しが {len(s.text)} 字あります。{rules.title_max} 字までにしてください(長い文は、本文に書きます)。"))
        elif nums:
            quotes = " ".join(good[m] for m in s.marks if m in good)
            if not s.marks:
                findings.append(Finding("C6", s.line, f"数「{'・'.join(nums)}」のある文に、根拠の印がありません。資料の一節を根拠にして、印を付けてください。"))
            else:
                for n in nums:
                    if not has_number(quotes, n):
                        findings.append(Finding("C6", s.line, f"数「{n}」が、この文の根拠の一節の中にありません。"))
        kanji_text = visible
        for word in _KANJI_OK:
            kanji_text = kanji_text.replace(word, "＿")
        for m in _KANJI_NUM.finditer(kanji_text):
            findings.append(Finding("C6", s.line, f"「{m.group(0)}」は漢数字です。量は算用数字で書いてください(資料と照らせません)。"))

    # 書いてよい形。ここを通ったものだけが、「表示される文」を迷わず作れる
    # 形と字は、印を外した本文(書き出すものと同じ)で見る。印の有る形で見ると、印を外したときに別の形になるものを見逃す
    exported = strip_marks(draft)
    for no, msg in mark_problems(draft):
        findings.append(Finding("C4", no, msg + "。"))
    for no, msg in char_problems(exported)[:8]:
        findings.append(Finding("C1", no, msg + "。"))
    for no, msg in form_problems(exported):
        findings.append(Finding("C7", no, msg + "。"))

    # C7・C8 は、印を外した本文(書き出すものと同じ)の、表示される文に掛ける
    body_lines = exported.split("\n")
    targets: list[tuple[int, str]] = []
    for no, raw in enumerate(body_lines, 1):
        targets += [(no, m.group(3)) for m in LINK.finditer(raw)]
        targets += [(no, u) for u in _urls(LINK.sub(" ", raw))]
        visible = norm(shown(raw))
        targets += [(no, u) for u in _urls(visible)]                      # 全角で書いた https:// も、半角にそろえた形で拾う
        targets += [(no, "http://" + m.group(0)) for m in _BARE.finditer(URL.sub(" ", visible))]   # www. から始まる字は、表示でリンクになる
        if _SCHEME.search(visible):
            findings.append(Finding("C7", no, "http・https でないリンク先に見える字(://)があります。消してください。"))
        for m in _MAIL.finditer(URL.sub(" ", visible)):
            host = m.group(1).lower()
            if not any(host == h or host.endswith("." + h) for h in rules.allowed_hosts):
                findings.append(Finding("C7", no, f"メールアドレスの先「{host[:60]}」は、決まりの allowed_hosts にありません。"))
        # C8 禁止の語
        for p in rules.banned_phrases:
            if norm(p) in visible:
                findings.append(Finding("C8", no, f"決まりで使わない語「{p}」があります。"))
    # 段落の中の改行は、表示で消えることがある。行をまたいだ語も、つないだ形で見る
    run: list[tuple[int, str]] = []
    for no, raw in enumerate(body_lines + [""], 1):
        if raw.strip():
            run.append((no, norm(shown(raw)).strip()))
            continue
        if len(run) > 1:
            joined = "".join(t for _, t in run)
            for p in rules.banned_phrases:
                if norm(p) in joined and not any(norm(p) in t for _, t in run):
                    findings.append(Finding("C8", run[0][0], f"決まりで使わない語「{p}」があります(行をまたいでいます)。"))
        run = []
    for no, t in sorted(set(targets)):
        try:
            parts = urlsplit(t if "://" in t else "")
            host = (parts.hostname or "").lower()
            netloc = parts.netloc.lower()
        except ValueError:
            parts, host, netloc = None, "", ""
        ok = (
            parts is not None
            and parts.scheme in ("http", "https")
            and _HOST.fullmatch(netloc) is not None   # 「evil.example;.許可した所」のような、記号をはさんだ名前を通さない
            and any(host == h or host.endswith("." + h) for h in rules.allowed_hosts)
        )
        if not ok:
            findings.append(Finding("C7", no, f"リンク先「{(netloc or t)[:60]}」は、決まりの allowed_hosts にありません。消すか、責任者に決まりへの追加を相談してください。"))

    # C9 直しで増えた名前と強い言い方は、資料・企画・直しを頼んだ人の言葉のどれかに在ること。
    # 直しを頼むと、頼んでいない所まで話が広がることがある。直す前の版が在るときだけ見る
    added: list[str] = []
    if job.prev_draft.is_file():
        try:
            prev = norm(shown(strip_marks(read_text(job.prev_draft.read_bytes()))))
            note = read_text(job.prev_note.read_bytes()) if job.prev_note.is_file() else ""
        except UnicodeDecodeError:
            prev, note = "", ""
            findings.append(Finding("C1", None, "直す前の版(prev)を読めません。直しを、頼みなおしてください。"))
        # 照らす相手の企画は、「書いてよいこと」の側だけ。「◯◯の名前は出さない」と書いた名前を、在ってよい字にしない
        brief = _brief_text(job)
        haystack = ("".join(sources.values()) + squeeze(brief) + squeeze(note)).casefold()
        known = {norm(w) for w in rules.known_words}
        prev_names = set(names(prev))
        around = "\n".join([prev, *plain_sources, norm(brief), norm(note)])
        familiar = set(_KATA_RUN.findall(around))
        # 英字の名前は、語として比べる(資料の長い語の一部に当たっただけでは、通さない)
        latin_known = {w.casefold() for w in names(around)}
        prev_flat = squeeze(prev)
        visible_lines = [norm(shown(raw)) for raw in body_lines]
        # 強い言い方は、行をまたいでも、空白をはさんでも、同じ語として数える。前の版より回数が増えていたら「増えた」
        flat = squeeze("".join(visible_lines))
        words: list[tuple[str, str, int | None]] = []
        for no, visible in enumerate(visible_lines, 1):
            words += [(w, "名前", no) for w in names(visible) if w not in prev_names]
        whole = "\n".join(visible_lines)
        for w in split_names(whole, familiar):
            if w not in prev_names and w not in familiar:
                words.append((w, "名前", None))
        for p in rules.strong_phrases:
            w = squeeze(norm(p))
            if w and flat.count(w) > prev_flat.count(w):
                line = next((no for no, v in enumerate(visible_lines, 1) if w in squeeze(v)), None)
                words.append((w, "強い言い方", line))
        seen: set[str] = set()
        for w, kind, no in words:
            if w in seen or w in known:
                continue
            seen.add(w)
            added.append(w)
            missing = w.casefold() not in latin_known if kind == "名前" and w[:1].isascii() else squeeze(w).casefold() not in haystack
            if missing:
                findings.append(Finding("C9", no, f"直しで増えた{kind}「{w[:40]}」が、資料にも、直しの頼みにもありません。消すか、資料に在る言い方にしてください。"))

    findings = sorted(set(findings), key=lambda f: (f.line or 0, f.code, f.message))
    return Result(findings, title, body_chars, sentences, claims, tuple(added), tuple((p["name"], p["url"]) for p in pages))
