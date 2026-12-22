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
    [string]$Python = "backend\.venv\Scripts\python.exe"
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $Python)) {
    Write-Error "虚拟环境不存在：$Python —— 先建 backend\.venv 并安装依赖（见 RUNBOOK 1.2）。"
    exit 1
}

Push-Location (Join-Path $PSScriptRoot "..\backend")
try {
    & $Python scripts/agent_task_worker.py
}
finally {
    Pop-Location
}
