"""重建时先写同目录临时文件，失败时保留上一次可用产物。"""

from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Iterator


@contextmanager
def staged_file(target: Path) -> Iterator[Path]:
    target.parent.mkdir(parents=True, exist_ok=True)
    # 同目录保证替换不跨文件系统。先关句柄，Windows 才能让 SQLite 重新打开。
    with NamedTemporaryFile(
        dir=target.parent, prefix=target.name + ".", delete=False
    ) as tmp:
        pending = Path(tmp.name)
    try:
        yield pending
        # 只有调用方完整写入并关闭后才发布。每次替换只保证单个文件完整。
        pending.replace(target)
    finally:
        pending.unlink(missing_ok=True)
