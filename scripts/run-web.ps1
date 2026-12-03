<#
.SYNOPSIS
    启动前端（Vite 开发服务器）。

.DESCRIPTION
    没装依赖会提前拦下并告诉你怎么办；端口占用同理。

    后端不在默认的 8000 时，用 `-ApiPort` 告诉它：本脚本会设 `VITE_API_TARGET`，
    Vite 的 `/api`、`/health` 代理跟着改（代理写死在 vite.config.ts 里会静默连错）。

.EXAMPLE
    .\scripts\run-web.ps1

.EXAMPLE
    .\scripts\run-web.ps1 -ApiPort 8001 -Port 5174
#>
[CmdletBinding()]
param(
    [ValidateRange(1, 65535)]
    [int]$Port = 5173,

    [ValidateRange(1, 65535)]
    [int]$ApiPort = 8000
)

$ErrorActionPreference = 'Stop'

$frontend = Join-Path (Split-Path -Parent $PSScriptRoot) 'frontend'

if (-not (Test-Path -LiteralPath (Join-Path $frontend 'node_modules'))) {
    throw "前端依赖还没装：cd frontend; npm install"
}

$busy = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($busy) {
    throw "$Port 端口已被占用（PID $($busy[0].OwningProcess)）。先停掉它，或用 -Port 换一个端口。"
}

# 代理目标：Vite 在 vite.config.ts 里读它（默认 http://127.0.0.1:8000）
$env:VITE_API_TARGET = "http://127.0.0.1:$ApiPort"

Write-Host "前端启动中 → http://localhost:$Port   （Ctrl+C 停止）"
if ($ApiPort -ne 8000) {
    Write-Host "  代理 /api 与 /health → http://127.0.0.1:$ApiPort"
}

# 输出同时写入日志：窗口被意外关掉时，start.ps1 的失败分支和用户本人
# 仍能从这里看到真实报错（每次启动覆盖旧内容，只保留最近一次）。
$logDir = Join-Path (Split-Path -Parent $PSScriptRoot) 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$logFile = Join-Path $logDir 'run-web.latest.log'
Write-Host "日志 → $logFile"

Set-Location $frontend
npm run dev -- --port $Port 2>&1 | Tee-Object -FilePath $logFile
