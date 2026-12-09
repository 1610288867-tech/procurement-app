"""导出 OpenAPI 契约到 backend/openapi.json。

这是前端代码生成（frontend/src/api/generated）与 CI 契约漂移检查的共同输入。

用法（在 backend 目录下）：

    python -m scripts.export_openapi

为什么导出**文件**而不是起服务再抓 /openapi.json：
生成与 CI 校验必须对着同一份确定的契约；起服务会把"服务是否就绪"
变成校验的前置条件。app.openapi() 在进程内就能算出同样的结果，
不需要数据库，也不需要网络。
"""

import contextlib
import json
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        with contextlib.suppress(OSError, ValueError):
            _stream.reconfigure(encoding="utf-8", errors="replace")

# 直接以文件方式运行时（python scripts/export_openapi.py）也能 import app：
# backend 目录放进 sys.path，与 scripts/seed.py 的 -m 约定等价。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.main import app  # noqa: E402  必须在 sys.path 注入之后导入

OUT = Path(__file__).resolve().parents[1] / "openapi.json"

spec = app.openapi()
# sort_keys + 稳定的缩进：同一份代码重复导出必须字节一致，
# 否则 CI 的 git diff 漂移检查会把"格式抖动"误报成契约变化。
OUT.write_text(
    json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
    newline="\n",
)
print(f"已导出 OpenAPI：{OUT}")
print(f"路径 {len(spec.get('paths', {}))} 条 / 操作 "
      f"{sum(len(p) for p in spec.get('paths', {}).values())} 个")
