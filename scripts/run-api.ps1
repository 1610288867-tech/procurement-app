<#
.SYNOPSIS
    启动后端（uvicorn，带热重载）。

.DESCRIPTION
    用 backend 目录下的虚拟环境跑 uvicorn。两种常见错误会被提前拦下，
    而不是给你一个"看起来启动了、其实没监听"的进程：

      - 虚拟环境不存在  → 告诉你先怎么建
      - 端口已被占用    → 告诉你被哪个 PID 占了

    热重载需要 watchfiles（已在 requirements.txt 的「开发工具」里）。

    ⚠️ 换端口要**两边一起换**：前端的 `/api`、`/health` 代理默认指向 8000，
    只起后端 `-Port 8001` 而前端还在等 8000 时，页面会一直转圈、日志里是 ECONNREFUSED。
    正确做法：`run-api.ps1 -Port 8001` 之后再 `run-web.ps1 -ApiPort 8001`
    （后者会设 `VITE_API_TARGET`，见 vite.config.ts）。

.EXAMPLE
    .\scripts\run-api.ps1

.EXAMPLE
    .\scripts\run-api.ps1 -Port 8001     # 前端要同时 run-web.ps1 -ApiPort 8001
#>
[CmdletBinding()]
param(
    [ValidateRange(1, 65535)]
    [int]$Port = 8000
)

$ErrorActionPreference = 'Stop'

$backend = Join-Path (Split-Path -Parent $PSScriptRoot) 'backend'
$python = Join-Path $backend '.venv\Scripts\python.exe'

if (-not (Test-Path -LiteralPath $python)) {
    throw "找不到虚拟环境：$python`n先建一个：cd backend; py -3.12 -m venv .venv; .\.venv\Scripts\Activate.ps1; python -m pip install -r requirements.txt --only-binary=:all:"
}

$llama = Join-Path $backend '.llamacpp'
$aiFiles = @(
    (Join-Path $llama 'llama-server.exe'),
    (Join-Path $llama 'models\Qwen3-4B-Instruct-2507-Q4_K_M.gguf'),
    (Join-Path $llama 'models\bge-small-zh-v1.5-f16.gguf')
)
if ($aiFiles | Where-Object { -not (Test-Path -LiteralPath $_) }) {
    Write-Warning "本地 AI 运行时或模型资产不完整：业务功能可正常使用，AI 问答/检索会明确失败；准备方法见 RUNBOOK 1.8。"
}

$busy = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($busy) {
    throw "$Port 端口已被占用（PID $($busy[0].OwningProcess)）。先停掉它，或用 -Port 换一个端口。"
}

Write-Host "后端启动中 → http://127.0.0.1:$Port/docs   （Ctrl+C 停止）"

# 输出同时写入日志：窗口被意外关掉时，start.ps1 的失败分支和用户本人
# 仍能从这里看到真实报错（每次启动覆盖旧内容，只保留最近一次）。
$logDir = Join-Path (Split-Path -Parent $PSScriptRoot) 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$logFile = Join-Path $logDir 'run-api.latest.log'
Write-Host "日志 → $logFile"

Set-Location $backend
& $python -m uvicorn app.main:app --reload --port $Port 2>&1 | Tee-Object -FilePath $logFile
