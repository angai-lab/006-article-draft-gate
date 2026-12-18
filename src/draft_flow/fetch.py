"""ページを、プログラムが自分で開いて取る。AI が「このページにこう書いてあった」と言ったことを、信じない。

取ってよい先は、決まりに書いた名前だけ。https だけ。社内の番地(自分の機械、社内の網)は開かない。
転送されたら、転送先も同じ決まりで見なおす。大きすぎるもの、文字でないもの、時間のかかりすぎるものは取らない。
確かめた番地に、そのままつなぐ(確かめたあとで、名前の指す先を変えられても、行き先は変わらない)。
"""
import codecs
import hashlib
import http.client
import ipaddress
import re
import socket
import ssl
import threading
import time
import unicodedata
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Callable
from urllib.parse import quote, urldefrag, urljoin, urlsplit

from .flowrules import LOCAL_HOSTS, FlowRules

MAX_HOPS = 3
MAX_URL = 2000
_HOST = re.compile(r"[a-z0-9.-]+(?::[0-9]+)?")
_HEADER_CHARSET = re.compile(r"charset\s*=\s*[\"']?([A-Za-z0-9_-]+)", re.I)
# 使う文字コードは、日本語のページでふつうに使われるものだけ。ページが名前を指せるので、何でも受けると、見えている字と違う文を作れる。
# ISO-2022-JP は入れない(切りかえの印の読み方が、ブラウザとこのプログラムでずれる)
_CODECS = {"utf-8", "shift_jis", "cp932", "euc_jp", "ascii", "utf-8-sig"}
MAX_DEPTH = 5000
# 字の並ぶ向きを変える字。画面では「10」に見える所が、取り出すと「01」になる
_BIDI = set("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
_TEXT_TYPES = ("text/html", "text/plain", "application/xhtml+xml")
# NAT64 と、IPv4 を移した形。どれも、中の網の IPv4 に届くことがある
_NAT64 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"), ipaddress.ip_network("::ffff:0:0:0/96"))


class FetchRefused(Exception):
    """取らなかった。kind は記録に残す分類、理由は人に見せる文。"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class Page:
    url: str          # 最後にたどり着いた先
    text: str         # 札を外した文
    sha256: str       # 取った中身(もとのバイト)のハッシュ


@dataclass(frozen=True)
class Reply:
    status: int
    content_type: str
    location: str
    body: bytes
    truncated: bool


# (先, つなぐ番地 か None, 1回の待ち秒, 大きさの上限) → 返事。転送は、たどらない
Transport = Callable[[str, "str | None", int, int], Reply]
Resolver = Callable[[str], list[str]]


def show(text: str, limit: int = 80) -> str:
    """人に見せる文に入れる前に、制御の字を外して短くする(端末の表示を書きかえる字を、出さない)。"""
    return "".join(ch if unicodedata.category(ch)[0] != "C" else "?" for ch in text)[:limit]


def _public(ip) -> bool:
    if not ip.is_global or ip.is_multicast:
        return False
    if ip.version == 6:
        if ip.ipv4_mapped is not None:
            return _public(ip.ipv4_mapped)
        # IPv4 を埋めた古い形(::a.b.c.d)、NAT64、サイト内の番地は、中の網に届くことがある
        if int(ip) >> 32 == 0 or ip.is_site_local or any(ip in n for n in _NAT64):
            return False
    return True


def check_url(url: str, rules: FlowRules, resolve: Resolver) -> str | None:
    """開いてよい先かを見る。よければ、つなぐ番地を返す(自分の機械を許した先は None)。"""
    if len(url) > MAX_URL or any(unicodedata.category(ch)[0] in "CZ" for ch in url):
        # 空白や制御の字は、見る側とつなぐ側で、読み方がずれる
        raise FetchRefused("bad_url", f"先の書き方に、空白か制御の字が在るか、長すぎます: {show(url)}")
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        netloc = parts.netloc.lower()
        port = parts.port
    except ValueError:
        raise FetchRefused("bad_url", f"先の書き方が読めません: {show(url)}")
    # 自分の機械(見本とテスト)は、決まりで許したときだけ。http と、ふつうでないポートを許すのは、ここだけ
    local = rules.allow_local and host in LOCAL_HOSTS
    if parts.scheme != "https" and not (local and parts.scheme == "http"):
        raise FetchRefused("scheme", f"https でない先は開きません: {show(url)}")
    # 「名前@別の名前」「記号をはさんだ名前」は、見た目と行き先がずれる。名前とポートだけの形に限る
    if not host or not _HOST.fullmatch(netloc) or parts.username or parts.password:
        raise FetchRefused("bad_url", f"先の名前の形が、決まりに合いません: {show(netloc)}")
    if not any(host == h or host.endswith("." + h) for h in rules.hosts):
        raise FetchRefused("host", f"「{show(host, 60)}」は、決まり([research] hosts)にありません。開きません。")
    if local:
        return None
    if port not in (None, 443):
        raise FetchRefused("port", f"ふつうでないポートは開きません: {show(netloc)}")
    # 名前が許した所でも、指している番地が社内なら開かない(名前を社内に向けて、中のページを取らせる、を止める)
    try:
        addresses = [ipaddress.ip_address(a.split("%")[0]) for a in resolve(host)]
    except (OSError, ValueError):   # 引けない名前、長すぎる名前、番地でない答え
        raise FetchRefused("dns", f"「{show(host, 60)}」の番地を引けませんでした。")
    if not addresses:
        raise FetchRefused("dns", f"「{show(host, 60)}」の番地を引けませんでした。")
    if not all(_public(ip) for ip in addresses):
        raise FetchRefused("private", f"「{show(host, 60)}」は、社内か自分の機械の番地を指しています。開きません。")
    # つなぐのは、確かめた番地の1つ。IPv4 を先にする(IPv6 の出口が無い回線でも、取れるように)
    return str(min(addresses, key=lambda ip: (ip.version, int(ip))))


def system_resolve(host: str) -> list[str]:
    return sorted({info[4][0] for info in socket.getaddrinfo(host, None)})


class _Pinned(http.client.HTTPSConnection):
    """確かめた番地につなぐ。証明書は、名前で確かめる。"""

    def __init__(self, host, address, **kw):
        super().__init__(host, **kw)
        self._address = address

    def connect(self):
        sock = socket.create_connection((self._address, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _transfer(url: str, address: str | None, timeout: int, max_bytes: int, deadline: float, opened: list) -> Reply:
    parts = urlsplit(url)
    if parts.scheme == "https":
        context = ssl.create_default_context()
        conn = _Pinned(parts.hostname, address, port=parts.port or 443, timeout=timeout, context=context) if address \
            else http.client.HTTPSConnection(parts.hostname, parts.port or 443, timeout=timeout, context=context)
    else:
        conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout)
    opened.append(conn)
    try:
        # 日本語などをそのまま書いたパスは、% の形にしてから送る
        safe = "/%:@!$&'()*+,;=~-._"
        path = quote(parts.path or "/", safe=safe) + ("?" + quote(parts.query, safe=safe + "?") if parts.query else "")
        # 名乗りは、ふつうのツールとして。利用者や仕事が分かる字は入れない。縮めた中身は頼まない(ふくらむ量を読めない)
        conn.request("GET", path, headers={"User-Agent": "draft-flow/0.2 (+local tool)", "Accept": "text/html,text/plain", "Accept-Encoding": "identity"})
        r = conn.getresponse()
        chunks, size = [], 0
        while size <= max_bytes:
            if time.monotonic() > deadline:
                raise TimeoutError("too slow")
            # 届いた分だけを受け取る。「決めた量がそろうまで待つ」読み方だと、少しずつ送る相手に、期限を見ないまま付き合う
            chunk = r.read1(min(65536, max_bytes + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        if size <= max_bytes and r.length:   # 言われた長さまで届かないうちに、切れた
            raise http.client.IncompleteRead(b"")
        body = b"".join(chunks)
        return Reply(r.status, r.getheader("Content-Type", "") or "", r.getheader("Location", "") or "", body[:max_bytes], len(body) > max_bytes)
    finally:
        conn.close()


def system_transport(url: str, address: str | None, timeout: int, max_bytes: int) -> Reply:
    # 全体の待ち時間(1回の待ちの3倍)。受信ごとの待ちだけだと、ヘッダや本文を1字ずつ送る相手に、いつまでも付き合うことになる。
    # 別の糸で取りに行かせ、期限が来たら、つなぎを切って戻る
    total = timeout * 3
    box: dict = {}
    opened: list = []

    def work() -> None:
        try:
            box["reply"] = _transfer(url, address, timeout, max_bytes, time.monotonic() + total, opened)
        except BaseException as e:   # 糸の中の失敗は、呼んだ側で上げなおす
            box["error"] = e

    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(total)
    if t.is_alive():
        for conn in opened:
            try:
                if conn.sock is not None:
                    conn.sock.shutdown(socket.SHUT_RDWR)
                conn.close()
            except OSError:
                pass
        raise TimeoutError("too slow")
    if "error" in box:
        raise box["error"]
    return box["reply"]


def _hides(style: str) -> bool:
    # コメントやエスケープをはさんだ書き方は、読み方がブラウザとずれる。隠したものとして扱う
    return "\\" in style or "/*" in style or bool(_HIDE.search(style))


_ZERO = r"[+-]?(?:0*\.0+|0+\.?0*)(?![\d.])"
# 札に直接書いた隠し方のうち、よく使われる型。全部は並べきれない(仕様の「限界」に書く)
_HIDE = re.compile(
    rf"display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)|(?:font-size|opacity|width|height|max-width|max-height)\s*:\s*{_ZERO}"
    rf"|font\s*:\s*{_ZERO}|:\s*-[0-9]{{3,}}|scale\w*\(\s*{_ZERO}|clip(?:-path)?\s*:", re.I)


class _Text(HTMLParser):
    """札を外して、文だけにする。画面に出ない所は、文にしない。

    見分けられるのは、札の種類と、札に直接書かれた隠し方のうち主な型まで。別の所に書かれた見た目の決まり(CSS)で隠した文は、見分けられない。
    読み方がブラウザとずれそうな形は、「隠れている」側に倒す(取れない文が出るほうを選ぶ)。
    """

    _SKIP = {"script", "style", "noscript", "template", "svg", "head", "title", "iframe", "object", "datalist", "dialog", "details",
             "audio", "video", "canvas", "noembed", "noframes", "select", "textarea", "math"}
    _RAW = {"script", "style"}
    _VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr", "param"}
    _BLOCK = {"p", "div", "br", "hr", "li", "ul", "ol", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "main", "aside", "nav",
              "header", "footer", "blockquote", "pre", "dd", "dt", "dl", "table", "form", "figure", "figcaption", "address"}
    # 閉じを省ける札。同じ札がすぐ内側で開いたら、前のものを閉じる(<p>…<p>…)
    _AUTO = {"p", "li", "td", "th", "tr", "option", "dt", "dd"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.stack: list[str] = []                # 開いている札
        self.where: dict[str, list[int]] = {}     # 札の名前 → 積みの中の位置(内側が後ろ)
        self.hidden_from: int | None = None       # 隠している札のうち、いちばん外のものの位置
        self.odd = ""

    def _pop_to(self, i: int) -> None:
        while len(self.stack) > i:
            self.where[self.stack.pop()].pop()
        if self.hidden_from is not None and self.hidden_from >= len(self.stack):
            self.hidden_from = None

    def handle_starttag(self, tag, attrs):
        # 札の切れ目は、かならず空白にする。「1<b>0</b>年」が「10年」につながって、別の数として読まれるのを防ぐ
        self.parts.append("\n" if tag in self._BLOCK else " ")
        if tag in self._VOID:
            return
        if self.stack and (self.stack[-1] == "head" and tag == "body" or self.stack[-1] == tag and tag in self._AUTO):
            self._pop_to(len(self.stack) - 1)
        a: dict[str, str] = {}
        for k, v in attrs:
            a.setdefault(k, v or "")   # 同じ属性が2つ在れば、先のものを使う(ブラウザと同じ)
        hide = tag in self._SKIP or "hidden" in a or a.get("aria-hidden", "").lower() == "true" or _hides(a.get("style", ""))
        if len(self.stack) >= MAX_DEPTH:
            self.odd = self.odd or "札の入れ子が深すぎます"
            return
        if hide and self.hidden_from is None:
            self.hidden_from = len(self.stack)
        self.where.setdefault(tag, []).append(len(self.stack))
        self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        # <div hidden/> の「/」を、ブラウザは読みとばす(開いたままの札になる)。同じに扱う
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        self.parts.append("\n" if tag in self._BLOCK else " ")
        if tag in self._VOID:
            return
        at = self.where.get(tag)
        if not at:
            # 開いていない script や style の閉じ札は、入れ子に見せて中身を外に出す形。こういうページは、資料にしない
            if tag in self._RAW:
                self.odd = self.odd or "開いていない script か style の閉じが在ります"
            return
        # 隠している札が在るあいだは、それより外の札の閉じを受けない。外の札の閉じで、隠している所から抜けさせない
        if self.hidden_from is not None and at[-1] < self.hidden_from:
            return
        self._pop_to(at[-1])

    def handle_data(self, data):
        if self.hidden_from is None:
            self.parts.append(data)


class _MetaScan(HTMLParser):
    """本文の頭から、文字コードの宣言を拾う。拾うのは、meta の札の charset 属性か、http-equiv="content-type" の中だけ。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.name: str | None = None

    def handle_starttag(self, tag, attrs):
        if tag != "meta" or self.name is not None:
            return
        a: dict[str, str] = {}
        for k, v in attrs:
            a.setdefault(k, v or "")
        if "charset" in a:
            self.name = a["charset"].strip()
        elif a.get("http-equiv", "").lower() == "content-type":
            m = _HEADER_CHARSET.search(a.get("content", ""))
            self.name = m.group(1) if m else None

    handle_startendtag = handle_starttag


def _codec(content_type: str, body: bytes) -> str:
    # ブラウザと同じ順に決める。BOM → ヘッダ → 本文の頭の meta。順がずれると、見えている字と違う文を読むことになる
    if body.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    m = _HEADER_CHARSET.search(content_type)
    name = m.group(1) if m else None
    if name is None and not content_type.lower().startswith("text/plain"):
        scan = _MetaScan()
        try:
            scan.feed(body[:1024].decode("latin-1"))
        except Exception:   # 宣言を読めない頭は、宣言なしとして扱う
            scan.name = None
        name = scan.name
    try:
        found = codecs.lookup(name or "utf-8").name
    except (LookupError, ValueError):
        return "utf-8"
    return found if found in _CODECS else "utf-8"


_PROBES = ("<p>a</p><!-- HIDDEN", '<p>a</p><a title="HIDDEN', "<p>a</p><script>x</script HIDDEN", "<div><textarea></div>HIDDEN</textarea></div>")
_parser_checked: bool | None = None


def _parser_ok() -> bool:
    """この Python の HTML の読み方で、隠れた文が外に出ないか。古い版は、閉じていないコメントなどを文として出す。"""
    global _parser_checked
    if _parser_checked is None:
        ok = True
        for probe in _PROBES:
            t = _Text()
            t.feed(probe)
            t.close()
            ok = ok and "HIDDEN" not in "".join(t.parts)
        _parser_checked = ok
    return _parser_checked


def to_text(body: bytes, content_type: str) -> str:
    raw = body.decode(_codec(content_type, body), errors="replace")
    if content_type.lower().startswith("text/plain"):
        text = raw
    else:
        if not _parser_ok():
            raise FetchRefused("old_python", "この Python の版では、ページの隠れた文を見分けられません。Python を新しい版にしてから、やりなおしてください。")
        parser = _Text()
        parser.feed(raw)
        parser.close()
        if parser.odd:
            raise FetchRefused("odd_html", f"ページの形が崩れています({parser.odd})。資料にしません。")
        text = "".join(parser.parts)
    if _BIDI & set(text):
        raise FetchRefused("odd_html", "ページに、字の並ぶ向きを変える字が在ります(画面の見え方と、取り出した文がずれます)。資料にしません。")
    # タブや改ページは、字の切れ目。消すと「1(タブ)0」が「10」につながるので、先に空白にする
    text = re.sub(r"[\t\x0b\x0c\x1c-\x1f\x85]", " ", text.replace("\r\n", "\n").replace("\r", "\n"))
    # 上付きの数字、丸数字、分数、ローマ数字は、字をそろえると、ふつうの数字になる(10² → 102)。数として読ませない
    text = "".join("〓" if unicodedata.category(ch) in ("No", "Nl") else ch for ch in text)
    text = "".join(ch for ch in text if ch == "\n" or unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co", "Cn"))
    lines = [re.sub(r"[ \t　 ]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line) + "\n"


def _tidy(url: str) -> str:
    """# より後ろを落とし、名前の大文字を小文字にそろえる(同じページを、書き方のちがいで2度取らない)。"""
    if any(unicodedata.category(ch)[0] in "CZ" for ch in url):
        return url   # 空白や制御の字は、読むときに黙って落とされる。そのまま次の確かめに渡して、断らせる
    try:
        parts = urlsplit(urldefrag(url).url)
        return parts._replace(scheme=parts.scheme.lower(), netloc=parts.netloc.lower()).geturl()
    except ValueError:
        raise FetchRefused("bad_url", f"先の書き方が読めません: {show(url)}")


def fetch(url: str, rules: FlowRules, transport: Transport = system_transport, resolve: Resolver = system_resolve) -> Page:
    current = url.strip()
    try:
        current = _tidy(current)
        for _ in range(MAX_HOPS + 1):
            address = check_url(current, rules, resolve)
            reply = transport(current, address, rules.fetch_timeout, rules.max_bytes)
            if reply.status in (301, 302, 303, 307, 308):
                if not reply.location:
                    raise FetchRefused("redirect", f"転送先が書かれていません: {show(current)}")
                current = _tidy(urljoin(current, reply.location.strip()))
                continue
            if reply.status != 200:
                raise FetchRefused("status", f"ページが返りませんでした({reply.status}): {show(current)}")
            if reply.truncated:
                raise FetchRefused("too_big", f"大きすぎます({rules.max_bytes} バイトを超えました): {show(current)}")
            if not reply.content_type.lower().startswith(_TEXT_TYPES):
                raise FetchRefused("type", f"文字のページではありません({show(reply.content_type, 40) or '種類なし'}): {show(current)}")
            return Page(current, to_text(reply.body, reply.content_type), hashlib.sha256(reply.body).hexdigest())
        raise FetchRefused("redirect", f"転送が {MAX_HOPS} 回を超えました: {show(url)}")
    except FetchRefused:
        raise
    except Exception as e:   # 通信の失敗、壊れた返事、思いがけない形。どれも「取らなかった」として返し、流れを止めない
        raise FetchRefused("network", f"開けませんでした({type(e).__name__}): {show(current)}")
