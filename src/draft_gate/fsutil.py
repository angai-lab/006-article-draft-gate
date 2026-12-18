import os
import tempfile
from pathlib import Path


def write_atomic(path: Path, data: bytes) -> None:
    """一時ファイルに書いてから名前を変える。途中で止まっても、半分だけ書けたファイルを残さない。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
