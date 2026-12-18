import argparse
import sys
from pathlib import Path

from . import __version__
from .commands import cmd_approve, cmd_check, cmd_export, cmd_new, cmd_status, cmd_verify_log
from .errors import GateError, Refused


def _tty_confirm():
    # 承認は、人が端末で打つ操作に限る。AI のツール(Claude Code の Bash など)や、パイプ・スクリプトからは端末にならない。
    # 鍵ではなく柵。わざと端末を装えば越えられるので、投稿の権限を AI に渡さないことと組にして使う。
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise Refused("承認は、人が端末で自分で打つ操作です。ここは端末ではないので、受けません。")
    return input


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="draft-gate", description="AI が書いた下書きを確かめ、人が承認した版だけを書き出す。")
    p.add_argument("--version", action="version", version=f"draft-gate {__version__}")
    p.add_argument("--work", default="work", help="作業フォルダ(既定: work)")
    # --work は、コマンドの前でも後ろでも書ける(後ろに書く人が多く、そこで止まると先へ進めない)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--work", default=argparse.SUPPRESS, help="作業フォルダ(既定: work)")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, doc in (("new", "記事のフォルダを作る"), ("check", "下書きを資料と決まりに照らす"), ("export", "承認済みの版を、入稿用に書き出す")):
        sp = sub.add_parser(name, help=doc, parents=[common])
        sp.add_argument("job", help="記事の名前(例: 2027-01-yokushitsu)")
    sp = sub.add_parser("approve", help="検査に通った版を承認する(人が端末で打つ)", parents=[common])
    sp.add_argument("job")
    sp.add_argument("--by", required=True, help="承認する人の名前(rules.toml の approvers にある名前)")
    sub.add_parser("status", help="記事の一覧と、いまの状態", parents=[common])
    sub.add_parser("verify-log", help="記録が書きかえられていないかを確かめる", parents=[common])
    args = p.parse_args(argv)
    work = Path(args.work)
    try:
        if args.cmd == "new":
            job = cmd_new(work, args.job)
            print(f"作りました: {job.dir}\n次: {job.brief.name} に企画を書き、sources に資料を置きます。")
            return 0
        if args.cmd == "check":
            status, result = cmd_check(work, args.job)
            if result.ok:
                print(f"検査に通りました(版 {status.bundle[:12]}、本文 {result.body_chars} 字、根拠 {len(result.claims)} 件)。")
                print(f"人が読む紙: {status.job.review}")
                print("次: 人が紙を読み、よければ端末で approve を打ちます。AI は approve を実行しません。")
                return 0
            print(f"検査に通りませんでした({len(result.findings)} 件)。")
            for f in result.findings:
                print("  " + f.render())
            return 1
        if args.cmd == "approve":
            confirm = _tty_confirm()
            status = cmd_approve(work, args.job, args.by, confirm)
            print(f"承認を記録しました: {args.job}(版 {status.bundle[:12]}、{status.approval.data['by']}、{status.approval.at})")
            print(f"次: draft-gate export {args.job}")
            return 0
        if args.cmd == "export":
            status, dest, fresh = cmd_export(work, args.job)
            print(("書き出しました: " if fresh else "すでに書き出してあります: ") + str(dest))
            print("投稿は、人が article.md を投稿の画面に貼って行います。このツールは投稿しません。")
            return 0
        if args.cmd == "status":
            rows, odd = cmd_status(work)
            for name in odd:
                print(f"※ jobs/{name[:40]} は、記事の名前の決まり(英小文字・数字・ハイフン)に合わないので、数えていません。")
            if not rows:
                print("記事がまだありません。draft-gate new <名前> で作ります。")
                return 0
            for s in rows:
                extra = ""
                if s.state == "検査で不合格":
                    extra = f"({s.findings} 件)"
                if s.approval:
                    extra += f" 承認: {s.approval.data['by']} {s.approval.at}"
                if s.export:
                    extra += f" 書き出し: v{s.export.data['version']}"
                if s.note:
                    extra += f" ※{s.note}"
                print(f"{s.job.id:<32} {s.state}{'  版 ' + s.bundle[:12] if s.bundle else ''} {extra}".rstrip())
            return 1 if any(s.note for s in rows) else 0
        if args.cmd == "verify-log":
            count, problems = cmd_verify_log(work)
            if problems:
                print(f"記録は {count} 行。合わないところがあります。")
                for m in problems:
                    print("  " + m)
                return 1
            print(f"記録は {count} 行。鎖はつながっていて、書き出しの証跡とも合っています。")
            return 0
    except GateError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return e.exit_code
    except (OSError, ValueError, RecursionError) as e:
        # 読めないファイル、フォルダとファイルの取りちがえ、深すぎる JSON など。長い英語の跡ではなく、1行で返す
        name = getattr(e, "filename", None)
        print(f"エラー: ファイルを扱えませんでした({type(e).__name__}{': ' + str(name) if name else ''})。場所と中身を確かめてください。", file=sys.stderr)
        return 2
    return 2
