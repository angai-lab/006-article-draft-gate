import argparse
import signal
import sys
from pathlib import Path

from draft_gate import __version__
from draft_gate.errors import GateError

from .flow import Outcome, Research, research, revise, run, unfinished


def _stop_cleanly(signum, frame):
    # 端末を閉じた・止められたときも、Ctrl-C と同じ道で終わる(直しの途中なら、頼む前の版に戻してから終わる)
    raise SystemExit(128 + signum)


def _show_research(found: Research) -> None:
    print(f"調べる係が挙げたページ: {found.asked} つ。プログラムが自分で開いて、資料にしたのは {len(found.saved)} つ。")
    for name, url, kept in found.saved:
        print(f"  {name} ← {url}(在った一節 {kept} つ)")
    print(f"一節: 在った {found.kept} つ / ページに無くて捨てた {found.dropped} つ")
    for _, reason in found.refused:
        print("  取らなかった: " + reason)


def _show_outcome(out: Outcome, job: str) -> int:
    if out.research is not None:
        _show_research(out.research)
    for no, found in enumerate(out.history, 1):
        if found:
            # 止まった理由は、番号ごとの数だけを出す(全文は、最後の回のものだけ)
            codes = sorted({f.split(']')[0].lstrip('[') for f in found})
            print(f"{no} 回目: 検査で {len(found)} 件({'・'.join(codes)})。" + ("理由を渡して、書きなおさせます。" if no < len(out.history) else ""))
    if out.result.ok:
        print(f"検査に通りました({out.rounds} 回目。版 {out.status.bundle[:12]}、本文 {out.result.body_chars} 字、根拠 {len(out.result.claims)} 件)。")
        print(f"人が読む紙: {out.status.job.review}")
        print(f"次: 人が紙を読み、よければ端末で draft-gate approve {job} --by 名前 を打ちます。このコマンドは、承認も投稿もしません。")
        return 0
    print(f"{out.rounds} 回 書かせましたが、検査に通りませんでした({len(out.result.findings)} 件)。止めます。")
    for f in out.result.findings:
        print("  " + f.render())
    if out.restored:
        print(f"下書きは、直しを頼む前の版に戻しました(いまの状態: {out.status.state})。通らなかった直しは、残していません。")
        print("次: 理由を見て、頼み方を変えるか、頼みに要る資料を足して、もう一度 draft-flow revise。")
    else:
        print("次: 理由を見て、資料か企画を足すか、もう一度 draft-flow run を回します。")
    return 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="draft-flow", description="調べる・書く・確かめるを回し、承認待ちまで進める。承認と投稿はしない。")
    p.add_argument("--version", action="version", version=f"draft-flow {__version__}")
    p.add_argument("--work", default="work", help="作業フォルダ(既定: work)")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--work", default=argparse.SUPPRESS, help="作業フォルダ(既定: work)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("run", help="1本を、承認待ちまで進める", parents=[common])
    sp.add_argument("job")
    sp.add_argument("--no-research", action="store_true", help="ページを取りに行かず、置いてある資料だけで書く")
    sp = sub.add_parser("research", help="ページを取って、在った一節だけを資料にする", parents=[common])
    sp.add_argument("job")
    sp.add_argument("--answer", help="調べる係の答えを書いたファイル(AI を呼ばずに、これを使う)")
    sp = sub.add_parser("revise", help="人の頼みで直す", parents=[common])
    sp.add_argument("job")
    g = sp.add_mutually_exclusive_group(required=True)
    g.add_argument("--note", help="直してほしいこと")
    g.add_argument("--note-file", help="直してほしいことを書いたファイル")
    args = p.parse_args(argv)
    work = Path(args.work)
    for name in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            try:
                signal.signal(getattr(signal, name), _stop_cleanly)
            except (ValueError, OSError):   # 主の糸でないとき(テストなど)は、付けられない
                pass
    try:
        if unfinished(work, args.job):
            print("注意: 前の回が、途中で終わっています(記録に、終わりの行がありません)。強制終了や電源切れのときは、下書きが頼む前に戻っていないことがあります。"
                  f"draft-gate status で、いまの状態を確かめてください: {args.job}", file=sys.stderr)
        if args.cmd == "run":
            return _show_outcome(run(work, args.job, do_research=not args.no_research), args.job)
        if args.cmd == "research":
            answer = Path(args.answer).read_text(encoding="utf-8") if args.answer else None
            found = research(work, args.job, answer=answer)
            _show_research(found)
            return 0 if found.saved else 1
        if args.cmd == "revise":
            note = Path(args.note_file).read_text(encoding="utf-8") if args.note_file else args.note
            return _show_outcome(revise(work, args.job, note), args.job)
    except GateError as e:
        print(f"エラー: {e}", file=sys.stderr)
        return e.exit_code
    except (OSError, ValueError, RecursionError) as e:
        name = getattr(e, "filename", None)
        print(f"エラー: ファイルを扱えませんでした({type(e).__name__}{': ' + str(name) if name else ''})。場所と中身を確かめてください。", file=sys.stderr)
        return 2
    return 2
