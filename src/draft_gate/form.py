"""下書きに書いてよい形。ここに無い書き方は、受けない。

止めたい書き方を1つずつ足していくと、きりがない(記号で数を割る、見えない字をはさむ、別のリンクの書き方を使う)。
書いてよい形を先に決めて、検査は「表示される文」(shown)に掛ける。形が狭いので、表示される文を迷わず作れる。

書いてよいもの: 見出し(# )、段落、箇条書き(- )、太字(**…**)、リンク([字](https://…))、URL、根拠の印([^c1])。
"""
import re
import unicodedata

MARK = re.compile(r"\[\^([A-Za-z0-9_-]+)\]")
# URL に使える字のうち、記法としても働く * [ ] \ は、入れない(「**URL**150万円」で、後ろの数まで URL に見せない)
URL = re.compile(r"https?://[A-Za-z0-9\-._~:/?#@!$&+,;=%]*", re.I)
LINK = re.compile(r"(!?)\[([^\[\]\n]*)\]\(([^()\s]*)\)")
# 太字の中身は、両端が空白でないこと(「** **」は、表示では横線になる)
BOLD = re.compile(r"\*\*(?=\S)([^*\n]+?)(?<=\S)\*\*")
MAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
# 見出しは、行の頭(半角の空白3つまで)の # と、半角の空白。全角の空白をはさんだ行は、表示では段落になることがある
HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+")
BULLET = re.compile(r"^ {0,3}- (?=\S)")
_ORDERED = re.compile(r"^\s*\d+[.)](?:\s|$)")
_ENTITY = re.compile(r"&(?:[A-Za-z][A-Za-z0-9]{1,31}|#[0-9]{1,7}|#[xX][0-9A-Fa-f]{1,6});")
# URL のすぐ後ろに続けてよい字。これ以外が続くと、URL の端の数が、文の数とつながって見える
_URL_TAIL = " \t\n\u3000)」』）。、（("
# 記法として働く半角の記号。リンク・太字・印・URL を外したあとに残っていたら、受けない
_SIGNS = {"`": "バッククォート", "~": "半角のチルダ", "\\": "バックスラッシュ", "<": "半角の <", ">": "半角の >", "|": "縦棒", "_": "アンダースコア", "*": "アスタリスク", "[": "半角の角かっこ", "]": "半角の角かっこ"}
_OK_CATEGORIES = {"Lu", "Ll", "Lt", "Lm", "Lo", "Nd", "Pc", "Pd", "Ps", "Pe", "Pi", "Pf", "Po", "Sm", "Sc", "Sk", "So", "Zs"}
_FILLERS = "ᅟᅠㅤﾠ\u2800\ufffc"   # 字の種類は「文字」だが、何も表示されない
_DIGITS = "0123456789０１２３４５６７８９"
# 印のすぐ後ろに続けてよい字。印は、文の終わりに置く(語・数・記法の途中に置くと、外したときに別の形になる)
_MARK_TAIL = "。！？!?」』）) \t（(、"
_SENT_END = "。！？!?」』"
# 数字のあとに空白をはさんで、数字・桁の語・小数点が続く形。表示では、つながった数に見える
_SPLIT_NUMBER = re.compile(r"[0-9０-９][ \t\u3000]+[0-9０-９十百千万億兆京〇.,．，]")
# 数字のすぐ隣に置くと、数字に見える字(英字の O と l、ギリシャ・キリルの似た字)
_LOOK_ZERO = "OoＯｏ\u039f\u03bf\u041e\u043e"
_LOOK_ONE = "lIＩｌ\u0406\u04cf"
_LATIN = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_EMOJI_BASE = "\u203c\u2049\u2139\u2122\u00a9\u00ae\u2934\u2935\u3030"   # 絵文字にもなる、ふつうの記号
_NUMBER_EMOJI = "\U0001f51f\U0001f4af"                      # 数を表す絵文字(10、100)


def strip_marks(text: str) -> str:
    """根拠の印を外した本文。書き出すのは、この形。印の中に印を入れた形は、無くなるまで外す。"""
    while True:
        out = MARK.sub("", text)
        if out == text:
            return out
        text = out


def shown(text: str) -> str:
    """表示される文。リンクは字に、太字は中身にする。数・語の検査は、この形に掛ける。"""
    text = LINK.sub(lambda m: m.group(2), text)
    while True:
        out = BOLD.sub(r"\1", text)
        if out == text:
            return out
        text = out


def char_problems(text: str) -> list[tuple[int, str]]:
    """使えない字。(行, 説明) を返す。見えない字・向きを変える字・丸数字などは、検査した形と表示がずれる。"""
    out = []
    text = unicodedata.normalize("NFC", text)   # 濁点が別の字になっている入力は、1字にまとめてから見る
    line, prev = 1, ""
    for i, ch in enumerate(text):
        nxt = text[i + 1 : i + 2]
        if ch == "\n":
            line, prev = line + 1, ""
            continue
        cat = unicodedata.category(ch)
        code = f"U+{ord(ch):04X}"
        if ch == "\t":
            pass
        elif ch in "\ufe0f\u200d" and prev and (unicodedata.category(prev) == "So" or prev in "\ufe0f\u200d" + _EMOJI_BASE or "\u2190" <= prev <= "\u21ff"):
            pass   # 絵文字の後ろの、絵文字用の字だけは通す
        elif ch in _NUMBER_EMOJI:
            out.append((line, f"数を表す絵文字「{ch}」は使えません。算用数字で書いてください"))
        elif cat in ("No", "Nl") and ch not in "〇":
            out.append((line, f"「{ch}」({code})は使えません。丸数字・ローマ数字・上付きの数字は、算用数字と字で書いてください"))
        elif cat == "Zs" and ch not in " \u3000":
            out.append((line, f"ふつうでない空白({code})があります。半角か全角の空白で書いてください"))
        elif (ch in _LOOK_ZERO and prev != "" and prev in _DIGITS and (nxt == "" or nxt not in _LATIN)) or (
            ch in _LOOK_ONE and nxt != "" and nxt in _DIGITS and (prev == "" or prev not in _LATIN)
        ):
            out.append((line, f"数字のすぐ隣の「{ch}」は、数字に見えます。算用数字で書いてください"))
        elif ch in "〇○◯" and prev in _DIGITS and prev != "":
            out.append((line, f"数字のすぐ後ろの「{ch}」は使えません。算用数字の 0 で書いてください"))
        elif cat == "Nd" and ch not in _DIGITS:
            out.append((line, f"「{ch}」({code})は使えません。数字は、算用数字(0〜9)で書いてください"))
        elif ch in _FILLERS or (cat not in _OK_CATEGORIES and ch != "〇"):
            out.append((line, f"見えない字か制御の字({code})があります。消してください"))
        prev = ch
    return out


def mark_problems(text: str) -> list[tuple[int, str]]:
    """根拠の印の置き場所。印を外した形が、印の有る形と同じ文として表示されること。text は、印の付いた下書き。"""
    out = []
    for no, raw in enumerate(text.split("\n"), 1):
        if re.match(r"^\s*\[\^[A-Za-z0-9_-]+\]:", raw):
            out.append((no, "脚注の定義([^c1]: …)は、下書きに書かないでください。根拠は claims.json に書きます"))
            continue
        bad = False
        for m in MARK.finditer(raw):
            # 太字の記号は、飛ばして見る(「**…です[^c1]**。」)
            before = MARK.sub("", raw[: m.start()]).rstrip().rstrip("*")
            after = MARK.sub("", raw[m.end():]).lstrip("*")
            # 文の終わりの前後(「…です[^c1]。」「…です。[^c1]」)か、行の終わり
            if not before or not (after[:1] == "" or after[:1] in _MARK_TAIL or before[-1:] in _SENT_END):
                bad = True
        # 印を外してから表示の形にしたものと、表示の形にしてから印を外したものが、同じであること
        if bad or shown(strip_marks(raw)) != strip_marks(shown(raw)):
            out.append((no, "根拠の印は、文の終わりに付けてください(語・数・リンクの途中や、行の頭には置けません)"))
    return out


def form_problems(text: str) -> list[tuple[int, str]]:
    """書いてよい形から外れた所。(行, 説明) を返す。text は、印を外した本文(書き出すものと同じ形)。"""
    out: list[tuple[int, str]] = []
    prev, prev_block = "", True
    for no, raw in enumerate(text.split("\n"), 1):
        if not raw.strip(" \t"):
            prev, prev_block = "", True
            continue
        if not raw.strip():
            out.append((no, "全角の空白だけの行があります。空の行にしてください"))
            continue
        if raw.startswith("\t") or raw.startswith("    "):
            out.append((no, "行の頭の字下げ(空白4つ以上・タブ)は使えません。行の頭から書いてください"))
        if _ORDERED.match(raw):
            out.append((no, "番号つきの箇条書き(行の頭の「1.」)は使えません。「- 」で書くか、文の中に書いてください"))
        if (re.match(r"^\s*[-=+](?:\s|$)", raw) and not BULLET.match(raw)) or re.match(r"^\s*[-=][-=\s]*$", raw):
            out.append((no, "箇条書きは、行の頭の「- 」(ハイフンと空白1つ)だけが使えます。「+」や、記号だけの行は使えません"))
        for m in LINK.finditer(raw):
            if m.group(1):
                out.append((no, "画像(![…](…))は使えません"))
            if not m.group(2).strip():
                out.append((no, "字の無いリンク [](…) があります。消してください"))
            label = unicodedata.normalize("NFKC", m.group(2)).lower()
            if "://" in label or "www." in label or "@" in label:
                out.append((no, "リンクの字に、URL やメールアドレスは書けません。URL は、そのまま書いてください"))
        line = shown(raw)
        # 段落の中の改行は、表示では空白になるか、消える。数の途中で折ると、つながって別の数に見える
        if prev and not prev_block and prev.rstrip()[-1:] in _DIGITS + ".," and line.lstrip()[:1] in _DIGITS + "十百千万億兆京〇.,．，":
            out.append((no, "数の途中で改行しています。数は、1行の中に書いてください"))
        prev, prev_block = line, bool(HEADING.match(raw))
        if _SPLIT_NUMBER.search(URL.sub(" ", line)):
            out.append((no, "数字のあとに、空白をはさんで数字や桁の語が続いています。数は、空白を入れずに書いてください(電話番号や日時は、ハイフンや「の」でつなぎます)"))
        rest = MAIL.sub(" ", URL.sub(" ", line))
        for ch in sorted({c for c in rest if c in _SIGNS}):
            out.append((no, f"{_SIGNS[ch]}「{ch}」は使えません。使える記法は、見出し・箇条書き(- )・太字(**…**)・リンク([字](https://…))だけです。字として書くなら、全角で書いてください"))
        if _ENTITY.search(raw):
            out.append((no, "文字参照(&…; の形)があります。字をそのまま書いてください"))
        bare = LINK.sub(" ", raw)
        for m in URL.finditer(bare):
            tail = bare[m.end() : m.end() + 1]
            # すぐ後ろに字が続くなら、ホストの名前が「/」で終わっていること。「example。evil.example」は、表示では別のホストのリンクになる
            host_closed = re.search(r"[/?#]", m.group(0).split("://", 1)[-1]) is not None
            after = bare[m.end() + 1 : m.end() + 2]
            # ホストだけの URL のあとは、空白か、文の終わりの1字(「…example。」で行が終わる、空白が続く)だけ
            open_ok = tail.isspace() or (tail in "。、)）」』" and (after == "" or after.isspace()))
            if tail and (tail not in _URL_TAIL or (not host_closed and not open_ok)):
                out.append((no, "URL のすぐ後ろに、字が続いています。URL の後ろは、空白か改行で区切ってください"))
                break
        for m in re.finditer(r"www\.[A-Za-z0-9.-]*", URL.sub(" ", unicodedata.normalize("NFKC", line)), re.I):
            tail = URL.sub(" ", unicodedata.normalize("NFKC", line))[m.end() : m.end() + 1]
            if tail and not tail.isspace() and tail not in "/?#":
                out.append((no, "www. で始まる字のすぐ後ろに、字が続いています。後ろは、空白か改行で区切ってください"))
                break
    return out
