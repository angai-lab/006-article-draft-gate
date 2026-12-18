"""文字のそろえ方。照らす前に、両方を同じ形にする。"""
import re
import unicodedata

_SPACE = re.compile(r"\s+")
# 数字と数字の間、数字と小数点・コンマの間の空白。詰めると、別の数になる(「2 4」→ 24、「1. 80」→ 1.80)
_DIGIT_GAP = re.compile(r"(?<=\d)\s+(?=[\d.,])|(?<=[.,])\s+(?=\d)")
# 「㎡」は NFKC で「m2」になり、2 が数として数えられてしまう。単位の中の数字は、先に字に置きかえる
_UNITS = str.maketrans({"㎡": "平米", "㎥": "立米", "㎠": "平方センチ", "㎤": "立方センチ", "㎢": "平方キロ", "㎟": "平方ミリ", "㎣": "立方ミリ", "㎦": "立方キロ"})


def norm(text: str) -> str:
    # 全角の数字・英字・記号を半角に寄せる。資料と下書きで入力の癖が違っても、同じ字として照らすため。
    # 目に見えない字(ゼロ幅の空白など)は取りのぞく。語の途中にはさんで検査を抜ける、を防ぐ
    text = unicodedata.normalize("NFKC", text.translate(_UNITS))
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf")


def squeeze(text: str) -> str:
    """空白と改行を取りのぞく。資料の折り返しの位置で、一節が切れて見つからなくなるのを防ぐ。

    数字と数字の間の空白だけは残す。「2 4 日」が「24日」につながって、別の数として通るのを防ぐ。
    """
    text = _DIGIT_GAP.sub("\0", norm(text))
    return _SPACE.sub("", text).replace("\0", " ")


# 桁の語(十・百・千・万・億・兆・京)は、数の一部として照らす。「5万円」の根拠で「5千万円」を通さないため。
# コンマは、3桁ごとの区切りの形(1,200)だけを1つの数と数える。「3,4日」を 34 にしない
MAGNITUDE = "十百千万億兆京"
# 桁の語のあとに数字が続く形(1億2000万、3万5千)は、まとめて1つの数。途中から切り出して「2000万」と読ませない
_ONE = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_NUM = re.compile(rf"{_ONE}(?:[{MAGNITUDE}]+{_ONE})*[{MAGNITUDE}]*")


def numbers(text: str) -> list[str]:
    """文の中の算用数字を、桁区切りを外した形で返す。桁の語が続けば、それも含める(80万、5千万)。"""
    return [m.group(0).replace(",", "") for m in _NUM.finditer(norm(text))]


def has_number(text: str, number: str) -> bool:
    """number が、text の中に「その数として」在るか。3 が 30 や 13 に当たらないようにする。"""
    return number in numbers(text)
