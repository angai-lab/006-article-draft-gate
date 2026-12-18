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
import time
import unicodedata
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Callable
from urllib.parse import urldefrag, urljoin, urlsplit

from .flowrules import LOCAL_HOSTS, FlowRules

MAX_HOPS = 3
MAX_URL = 2000
_HOST = re.compile(r"[a-z0-9.-]+(?::[0-9]+)?")
_HEADER_CHARSET = re.compile(r"charset\s*=\s*[\"']?([A-Za-z0-9_-]+)", re.I)
# 本文から文字コードを拾うのは、meta の札の中だけ(コメントや、見える文の中の「charset=」は拾わない)
_META_CHARSET = re.compile(rb"<meta\b[^>]{0,200}?charset\s*=\s*[\"']?([A-Za-z0-9_-]+)", re.I)
# 使う文字コードは、日本語のページでふつうに使われるものだけ。ページが名前を指せるので、何でも受けると、見えている字と違う文を作れる
_CODECS = {"utf-8", "shift_jis", "cp932", "euc_jp", "iso2022_jp", "ascii", "utf-8-sig"}
_TEXT_TYPES = ("text/html", "text/plain", "application/xhtml+xml")
_NAT64 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))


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
    return str(addresses[0])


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


def system_transport(url: str, address: str | None, timeout: int, max_bytes: int) -> Reply:
    parts = urlsplit(url)
    if parts.scheme == "https":
        context = ssl.create_default_context()
        conn = _Pinned(parts.hostname, address, port=parts.port or 443, timeout=timeout, context=context) if address \
            else http.client.HTTPSConnection(parts.hostname, parts.port or 443, timeout=timeout, context=context)
    else:
        conn = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout)
    # 全体の待ち時間。1回の受信ごとの待ちだけだと、少しずつ送る相手に、いつまでも付き合うことになる
    deadline = time.monotonic() + timeout * 3
    try:
        path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
        # 名乗りは、ふつうのツールとして。利用者や仕事が分かる字は入れない。縮めた中身は頼まない(ふくらむ量を読めない)
        conn.request("GET", path, headers={"User-Agent": "draft-flow/0.2 (+local tool)", "Accept": "text/html,text/plain", "Accept-Encoding": "identity"})
        r = conn.getresponse()
        chunks, size = [], 0
        while size <= max_bytes:
            if time.monotonic() > deadline:
                raise TimeoutError("too slow")
            chunk = r.read(min(65536, max_bytes + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        if r.length:   # 言われた長さまで届かないうちに、切れた
            raise http.client.IncompleteRead(b"")
        body = b"".join(chunks)
        return Reply(r.status, r.getheader("Content-Type", "") or "", r.getheader("Location", "") or "", body[:max_bytes], len(body) > max_bytes)
    finally:
        conn.close()


class _Text(HTMLParser):
    """札を外して、文だけにする。画面に出ない所は、文にしない。

    見分けられるのは、札の種類と、札に直接書かれた隠し方まで。別の所に書かれた見た目の決まり(CSS)で隠した文は、見分けられない。
    """

    _SKIP = {"script", "style", "noscript", "template", "svg", "head", "title", "iframe", "object", "datalist", "dialog", "details",
             "audio", "video", "canvas", "noembed", "noframes", "select", "textarea", "math"}
    _RAW = {"script", "style"}
    _VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr", "param"}
    _BLOCK = {"p", "div", "br", "hr", "li", "ul", "ol", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "main", "aside", "nav",
              "header", "footer", "blockquote", "pre", "dd", "dt", "dl", "table", "form", "figure", "figcaption", "address"}
    _HIDE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d])|opacity\s*:\s*0(?![.\d])", re.I)

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.stack: list[tuple[str, bool]] = []   # 開いている札と、その中を隠すか
        self.hidden = 0
        self.odd = False

    def handle_starttag(self, tag, attrs):
        # 札の切れ目は、かならず空白にする。「1<b>0</b>年」が「10年」につながって、別の数として読まれるのを防ぐ
        self.parts.append("\n" if tag in self._BLOCK else " ")
        if tag in self._VOID:
            return
        a = {k: (v or "") for k, v in attrs}
        hide = tag in self._SKIP or "hidden" in a or a.get("aria-hidden", "").lower() == "true" or bool(self._HIDE.search(a.get("style", "")))
        self.stack.append((tag, hide))
        self.hidden += hide

    def handle_startendtag(self, tag, attrs):
        self.parts.append("\n" if tag in self._BLOCK else " ")

    def handle_endtag(self, tag):
        self.parts.append("\n" if tag in self._BLOCK else " ")
        if tag in self._VOID:
            return
        names = [t for t, _ in self.stack]
        if tag not in names:
            # 開いていない script や style の閉じ札は、入れ子に見せて中身を外に出す形。こういうページは、資料にしない
            self.odd = self.odd or tag in self._RAW
            return
        # 閉じるのは、同じ名前の札まで。別の札の閉じで、隠している所から抜けさせない
        while self.stack:
            t, hide = self.stack.pop()
            self.hidden -= hide
            if t == tag:
                break

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _codec(content_type: str, body: bytes) -> str:
    m = _HEADER_CHARSET.search(content_type)
    name = m.group(1) if m else None
    if name is None:
        m = _META_CHARSET.search(body[:2048])
        name = m.group(1).decode("ascii") if m else "utf-8"
    try:
        found = codecs.lookup(name).name
    except (LookupError, ValueError):
        return "utf-8"
    return found if found in _CODECS else "utf-8"


def to_text(body: bytes, content_type: str) -> str:
    raw = body.decode(_codec(content_type, body), errors="replace")
    if content_type.lower().startswith("text/plain"):
        text = raw
    else:
        parser = _Text()
        parser.feed(raw)
        parser.close()
        if parser.odd:
            raise FetchRefused("odd_html", "ページの形が崩れています(開いていない script か style の閉じが在ります)。資料にしません。")
        text = "".join(parser.parts)
    # 上付きの数字、丸数字、分数、ローマ数字は、字をそろえると、ふつうの数字になる(10² → 102)。数として読ませない
    text = "".join("〓" if unicodedata.category(ch) in ("No", "Nl") else ch for ch in text)
    text = "".join(ch for ch in text if ch == "\n" or unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co", "Cn"))
    lines = [re.sub(r"[ \t　 ]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line) + "\n"


def fetch(url: str, rules: FlowRules, transport: Transport = system_transport, resolve: Resolver = system_resolve) -> Page:
    current = urldefrag(url.strip()).url
    try:
        for _ in range(MAX_HOPS + 1):
            address = check_url(current, rules, resolve)
            reply = transport(current, address, rules.fetch_timeout, rules.max_bytes)
            if reply.status in (301, 302, 303, 307, 308):
                if not reply.location:
                    raise FetchRefused("redirect", f"転送先が書かれていません: {show(current)}")
                current = urldefrag(urljoin(current, reply.location.strip())).url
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
