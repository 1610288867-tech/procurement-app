"""只读盘点 WAL 归档文件。

该脚本刻意不提供删除参数：WAL 是否可回收只能绑定“最新基础备份 + PITR 窗口”
由人工核对后执行，不能按文件年龄自动删除。
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("data/archive"))
    parser.add_argument("--json", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    files = [
        {
            "path": str(path),
            "size_bytes": path.stat().st_size,
        }
        for path in sorted(args.root.rglob("*"))
        if path.is_file()
    ]
    total = sum(int(item["size_bytes"]) for item in files)
    if args.json:
        print(json.dumps({"root": str(args.root), "files": files, "total_bytes": total}, ensure_ascii=False))
    else:
        print(f"root={args.root} files={len(files)} total_bytes={total}")
        for item in files:
            print(f"{item['path']}\t{item['size_bytes']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
