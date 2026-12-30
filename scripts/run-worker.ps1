<#
.SYNOPSIS
    启动 Agent 任务 Worker（独立进程）。

.DESCRIPTION
    用 backend 目录下的虚拟环境跑 scripts/agent_task_worker.py：
    取队列任务执行（只读问答），并负责巡检 —— 启动即判死上一进程
    留下的卡死任务（RISKS #41），每轮补发审批滞留提醒。

    docker compose 里同名服务（worker）跑的是同一份脚本；
    本机开发用 start.ps1 时由它在独立窗口拉起。

.EXAMPLE
    .\scripts\run-worker.ps1
#>
[CmdletBinding()]
param(
    # 默认路径用 $PSScriptRoot 拼成**绝对路径**（2026-12-22 审查 1.4 修复）：
    # 旧版写相对路径 `backend\.venv\Scripts\python.exe`，前置检查在仓库根执行
    # 能通过，但下一步 Push-Location backend 之后命令再解析它就指到了
    # `backend\backend\...` —— 实际起不来，新窗口里一闪而过。
    # 从仓库根、scripts 目录或任何 cwd 启动都必须成立，所以锚在脚本自身位置。
    [string]$Python = (Join-Path $PSScriptRoot "..\backend\.venv\Scripts\python.exe")
)

$ErrorActionPreference = "Stop"

# 显式传入的相对路径也先解析成绝对：后面要切目录，cwd 变了相对路径就错位
$resolvedPython = Resolve-Path -LiteralPath $Python -ErrorAction SilentlyContinue
if (-not $resolvedPython) {
    Write-Error "虚拟环境不存在：$Python —— 先建 backend\.venv 并安装依赖（见 RUNBOOK 1.2）。"
    exit 1
}

Push-Location (Join-Path $PSScriptRoot "..\backend")
try {
    # 脚本路径同样用绝对：不依赖当前目录
    & $resolvedPython.Path (Join-Path (Get-Location) "scripts\agent_task_worker.py")
}
finally {
    Pop-Location
}
