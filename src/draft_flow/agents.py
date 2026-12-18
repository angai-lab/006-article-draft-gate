"""AI を呼ぶ。係ごとに、使える操作を絞る。

調べる係: Web を探すことと、ページを開くことだけ。ファイルもコマンドも触れない。
書く係: 何も操作できない。渡した材料だけで書く。

どちらも、空のフォルダで動かす。利用者の設定・追加のツール・手順書は読ませない。
AI が返すのは文字だけ。ファイルに書くのは、このプログラム。
"""
import json
import subprocess
import tempfile
from typing import Callable

from draft_gate.errors import GateError

from .flowrules import LOCAL_HOSTS, FlowRules

ROLES = {"researcher": "WebSearch,WebFetch", "writer": ""}
_AUTH_WORDS = ("login", "log in", "authenticat", "unauthorized", "api key", "credential", "expired")


class AgentError(GateError):
    """AI を呼べなかった・答えを使えなかった。kind は記録に残す分類。"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def build_command(rules: FlowRules, role: str) -> list[str]:
    tools = ROLES[role]
    cmd = [
        *rules.ai_command, "-p",
        "--tools", tools,
        "--strict-mcp-config",         # 追加のツール(MCP)をつながない
        "--disable-slash-commands",    # 手順書(Skill)を使わせない
        "--setting-sources", "",       # 利用者・プロジェクトの設定とフックを読まない
        "--model", rules.researcher_model if role == "researcher" else rules.writer_model,
        "--output-format", "json",
    ]
    if tools:
        # 尋ねずに使ってよい操作。ページを開く操作は、決まりに書いた名前と、その下の名前だけ(ほかの先は、断られる)。
        # 読んだページの文に動かされて、社内の先を開く・頼みの中身を外の先に送る、をさせない
        allowed = ["WebSearch"]
        for h in rules.hosts:
            if h not in LOCAL_HOSTS:
                allowed += [f"WebFetch(domain:{h})", f"WebFetch(domain:*.{h})"]
        cmd += ["--allowedTools", ",".join(allowed)]
    return cmd


Runner = Callable[..., subprocess.CompletedProcess]


def call(rules: FlowRules, role: str, prompt: str, runner: Runner = subprocess.run) -> str:
    """AI を1回呼び、答えの文字を返す。頼む文は標準入力で渡す(長い資料でも、引数の長さに当たらない)。"""
    cmd = build_command(rules, role)
    with tempfile.TemporaryDirectory(prefix="draft-flow-") as empty:
        try:
            done = runner(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=rules.ai_timeout, cwd=empty)
        except (OSError, ValueError):   # コマンドが無い、実行できない、指定に使えない字が在る
            raise AgentError("not_found", f"AI のコマンド「{cmd[0]}」を起動できません。入っているかを確かめるか、rules.toml の [flow] ai_command を直してください。")
        except subprocess.TimeoutExpired:
            raise AgentError("timeout", f"AI の答えが {rules.ai_timeout} 秒たっても返りませんでした。時間をおいて、やりなおしてください。")
    try:
        data = json.loads(done.stdout)
        text = data["result"]
        failed = bool(data.get("is_error")) or done.returncode != 0 or not isinstance(text, str)
    except (ValueError, KeyError, TypeError, RecursionError):
        data, text, failed = {}, "", True
    if failed:
        seen = (str(text) + " " + (done.stderr or "") + " " + (done.stdout or "")[:400]).lower()
        if any(w in seen for w in _AUTH_WORDS):
            raise AgentError("auth", f"AI のログインが切れているようです。端末で「{cmd[0]}」を開いて、ログインしなおしてください。")
        raise AgentError("failed", f"AI が答えを返しませんでした(終了コード {done.returncode})。端末で「{cmd[0]} -p こんにちは」が動くかを確かめてください。")
    return text
