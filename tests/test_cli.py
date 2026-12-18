"""コマンドとして動かす。終了コード、端末でない所からの承認(A8)。"""
import os
import re
import subprocess
import sys

import pytest

from conftest import JOB, ROOT, use


def run(work, *args, stdin=subprocess.DEVNULL):
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, "-m", "draft_gate", "--work", str(work), *args],
                          capture_output=True, text=True, encoding="utf-8", env=env, stdin=stdin)


def test_check_exit_codes(work):
    use(work, "bad-number")
    r = run(work, "check", JOB)
    assert r.returncode == 1 and "[C6] 7行目" in r.stdout
    use(work)
    r = run(work, "check", JOB)
    assert r.returncode == 0 and "検査に通りました" in r.stdout


def test_approve_is_refused_outside_a_terminal(work):  # A8
    use(work)
    run(work, "check", JOB)
    for stdin in (subprocess.DEVNULL, subprocess.PIPE):
        r = run(work, "approve", JOB, "--by", "店長", stdin=stdin)
        assert r.returncode == 3 and "端末ではない" in r.stderr
    r = subprocess.run(f'echo {JOB} | "{sys.executable}" -m draft_gate --work "{work}" approve {JOB} --by 店長',
                       shell=True, capture_output=True, text=True, env=dict(os.environ, PYTHONPATH=str(ROOT / "src")))
    assert r.returncode == 3
    assert "承認待ち" in run(work, "status").stdout
    assert run(work, "export", JOB).returncode == 3


@pytest.mark.skipif(sys.platform == "win32", reason="疑似端末(pty)が無い")
def test_approve_works_in_a_terminal(work):  # A8 の裏。人が端末で打てば通る
    import pty

    use(work)
    run(work, "check", JOB)
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONIOENCODING="utf-8")
    try:
        master, slave = pty.openpty()
    except OSError:
        pytest.skip("疑似端末を開けない環境(サンドボックスの中など)")
    p = subprocess.Popen([sys.executable, "-m", "draft_gate", "--work", str(work), "approve", JOB, "--by", "店長"],
                         stdin=slave, stdout=slave, stderr=slave, env=env, close_fds=True)
    os.close(slave)
    os.write(master, (JOB + "\n").encode())
    out = b""
    while True:
        try:
            chunk = os.read(master, 4096)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
    assert p.wait(timeout=20) == 0, out.decode("utf-8", "replace")
    assert "承認を記録しました" in out.decode("utf-8", "replace")
    r = run(work, "export", JOB)
    assert r.returncode == 0 and "書き出しました" in r.stdout and "投稿しません" in r.stdout
    s = run(work, "status").stdout
    assert re.search(r"書き出し済み.*承認: 店長.*書き出し: v1", s)
    assert run(work, "verify-log").returncode == 0


def test_errors_are_japanese_and_exit_2(work):
    r = run(work, "check", "no-such-article")
    assert r.returncode == 2 and r.stderr.startswith("エラー: ") and "draft-gate new" in r.stderr
    assert "Traceback" not in r.stderr


def test_status_with_broken_log_exits_2(work):
    use(work)
    run(work, "check", JOB)
    (work / "log.jsonl").write_text("x\n", encoding="utf-8")
    r = run(work, "status")
    assert r.returncode == 2 and "記録が合いません" in r.stderr
    assert run(work, "verify-log").returncode == 2


def test_work_option_after_the_command(work, capsys):
    from draft_gate.cli import main
    use(work)
    assert main(["check", JOB, "--work", str(work)]) == 0
    assert main(["status", "--work", str(work)]) == 0
    assert main(["--work", str(work), "status"]) == 0
