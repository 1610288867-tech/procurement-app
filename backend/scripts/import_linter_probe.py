"""import-linter 自证探针：在 app/domain 里种一个必然违约的导入，
断言 lint-imports 真的会失败，然后还原。防「配置存在但永远绿」的形式主义。

用法（backend 目录下）：python scripts/import_linter_probe.py
退出码 0 = 探针有效；1 = import-linter 没能抓住必然违约（必须修）。
"""
import contextlib
import subprocess
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
PROBE = ROOT / "app" / "domain" / "_linter_probe_violation_tmp.py"


def main() -> int:
    PROBE.write_text("import sqlalchemy  # noqa: F401  必然违约样本（探针用，用完即删）\n", encoding="utf-8")
    try:
        broken = subprocess.run(
            [str(ROOT / ".venv" / "Scripts" / "lint-imports.exe")],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
        ).returncode != 0
    finally:
        with contextlib.suppress(OSError):
            PROBE.unlink()
    if not broken:
        print("FAIL：import-linter 没能抓住必然违约样本——契约或探针配置失效，必须修复。")
        return 1
    print("PASS：import-linter 抓住了必然违约样本（domain 违约被拦截）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
