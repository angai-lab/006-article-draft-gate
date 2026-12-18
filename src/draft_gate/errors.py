class GateError(Exception):
    """利用者に見せるエラー。何が・どこで・どう直すか を日本語で持つ。"""

    exit_code = 2


class Refused(GateError):
    """決まりによって断った操作(承認・書き出し)。使い方の誤りと区別する。"""

    exit_code = 3
