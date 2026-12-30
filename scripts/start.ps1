<#
.SYNOPSIS
    启动前后端（各开一个新窗口），并验证它们真的起来了。

.DESCRIPTION
    与 dev-up.ps1 的分工很清楚：

        dev-up.ps1  ->  Docker 引擎 + PostgreSQL 容器（基础设施）
        start.ps1   ->  后端 + 前端（应用，本脚本）

    两个都是幂等的：端口上已经有服务就跳过，不会起重复进程。

    启动后会**等到两个端口都能访问**，再打印地址和一次真实的后端就绪检查。
    这一步是有意加的 —— 之前吃过亏：页面开着、后端没跑时，Vite 代理会返回
    空响应体的 500，看起来像后端 bug，其实只是没启动。

.PARAMETER SkipWait
    只拉起进程，不等就绪。

.PARAMETER ApiOnly
    只起后端（dev-up.ps1 转发用）。

.PARAMETER WebOnly
    只起前端（dev-up.ps1 转发用）。

.EXAMPLE
    .\scripts\start.ps1

.NOTES
    前提：数据库容器在跑（先执行 .\scripts\dev-up.ps1）。
    本脚本只启动进程，不删任何数据。

    端口是**写死的 8000 / 5173**（就绪探测、Vite 代理都按这两个配）。
    要换端口就别用本脚本，分别起：
        .\scripts\run-api.ps1 -Port 8001
        .\scripts\run-web.ps1 -ApiPort 8001 -Port 5174
    Vite 的代理目标由 run-web.ps1 通过 `VITE_API_TARGET` 传下去。
#>
[CmdletBinding()]
param(
    [switch]$SkipWait,
    [switch]$ApiOnly,
    [switch]$WebOnly,

    [ValidateRange(5, 300)]
    [int]$TimeoutSeconds = 60
)

$ErrorActionPreference = 'Stop'

$repoRoot  = Split-Path -Parent $PSScriptRoot
$apiPort   = 8000
$webPort   = 5173
$container = 'procurement-db'

# 子脚本（run-api / run-web）把输出 tee 到这两个文件；
# 新窗口哪怕闪退/被关掉，失败原因也会留在这里，本脚本的失败分支还会把尾部贴出来。
$logDir    = Join-Path $repoRoot 'logs'
$apiLog    = Join-Path $logDir 'run-api.latest.log'
$webLog    = Join-Path $logDir 'run-web.latest.log'

if ($ApiOnly -and $WebOnly) {
    throw "-ApiOnly 和 -WebOnly 不能同时给（那等于什么都不起）。"
}

# 默认两边都起；给一个开关就只起那一边
$startApi = -not $WebOnly
$startWeb = -not $ApiOnly

function Test-PortBusy {
    param([Parameter(Mandatory)][int]$Port)
    return [bool](Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
}

function Start-InNewWindow {
    <#
        在新窗口里跑一个脚本（后端 / 前端）。

        用**当前这个 PowerShell 自己的可执行文件**，不要写死 powershell.exe：
        写死会把子窗口钉死在系统自带的 5.1 上 —— 父脚本在 7 里跑得好好的，
        子窗口却在 5.1 里跑，将来 run-api.ps1 / run-web.ps1 一旦用了 PowerShell 7
        的写法，就会出现"明明启动成功、新窗口却立刻报错"的怪事。

        为什么不用 $PSHOME：不同版本目录下的可执行文件名不一样
        （pwsh.exe / powershell.exe），直接取当前进程的映像路径最稳。
    #>
    param([Parameter(Mandatory)][string]$Script)
    # 取不到就退回 powershell.exe，不让这一步把整个启动流程卡住
    $shell = 'powershell.exe'
    try { $shell = (Get-Process -Id $PID).Path } catch { }
    # -NoLogo -NoProfile：子窗口是纯服务进程。个人 profile 只会拖慢启动，
    # profile 一旦报错，服务还没跑窗口就先一片红。
    Start-Process -FilePath $shell -ArgumentList @(
        '-NoLogo', '-NoProfile', '-NoExit', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $PSScriptRoot $Script)
    )
}

function Wait-HttpOk {
    param(
        [Parameter(Mandatory)][string]$Url,
        [Parameter(Mandatory)][ValidateSet('Api', 'Web')][string]$Service
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-ServiceResponding -Url $Url -Service $Service) { return $true }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Test-ServiceResponding {
    <#
        探测一次"这个地址是不是预期服务"。

        **不要用 -SkipHttpErrorCheck** —— 那是 PowerShell 7 才有的参数。
        在 Windows PowerShell 5.1 下它会直接报"找不到参数"，又被 catch 吞掉，
        于是探测永远失败：表现为等满 60 秒后假报"未就绪"，而服务其实是好的（实测踩过）。

        5.1 的兼容做法：非 2xx 会抛异常；catch 统一按未就绪处理，
        不再把"有服务监听"误判成"预期服务已可用"。
    #>
    param(
        [Parameter(Mandatory)][string]$Url,
        [Parameter(Mandatory)][ValidateSet('Api', 'Web')][string]$Service
    )
    try {
        # -UseBasicParsing：5.1 上没有它会去依赖 IE 引擎，可能直接报错；
        # PowerShell 7 也接受这个参数（只为向后兼容而保留）。
        $response = Invoke-WebRequest -Uri $Url -TimeoutSec 3 -UseBasicParsing
        if ($response.StatusCode -lt 200 -or $response.StatusCode -ge 300) {
            return $false
        }
        if ($Service -eq 'Api') {
            $payload = [string]$response.Content | ConvertFrom-Json
            return ($payload.status -eq 'ok')
        }

        # 根路径只认两个稳定 HTML 标记：开发版与 nginx 构建版都保留它们。
        # 这能区分前端页面和占住 5173 的 JSON/其他 HTTP 服务。
        $html = [string]$response.Content
        return ($html -match 'id="root"' -or $html -match '企业采购审批系统')
    } catch {
        return $false
    }
}

# ---- 前置检查：数据库容器 ----

$dbHealthy = $false
try {
    $status = docker inspect --format '{{.State.Health.Status}}' $container 2>$null
    $dbHealthy = ($LASTEXITCODE -eq 0 -and $status -eq 'healthy')
} catch {
    $dbHealthy = $false
}

if (-not $dbHealthy) {
    Write-Error "数据库容器 $container 未就绪。先执行 .\scripts\dev-up.ps1。"
    Write-Host ""
    exit 1
}

# ---- 前置检查：应用依赖与本地 AI 资产 ----

if ($startApi) {
    $apiPython = Join-Path $repoRoot 'backend\.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $apiPython)) {
        Write-Error "找不到后端虚拟环境：$apiPython`n先按 RUNBOOK 1.2 建环境：cd backend; py -3.12 -m venv .venv; .\.venv\Scripts\python.exe -m pip install -r requirements.txt --only-binary=:all:"
        exit 1
    }

    $llama = Join-Path $repoRoot 'backend\.llamacpp'
    $aiFiles = @(
        (Join-Path $llama 'llama-server.exe'),
        (Join-Path $llama 'models\Qwen3-4B-Instruct-2507-Q4_K_M.gguf'),
        (Join-Path $llama 'models\bge-small-zh-v1.5-f16.gguf')
    )
    if ($aiFiles | Where-Object { -not (Test-Path -LiteralPath $_) }) {
        Write-Host "  [提示] 本地 AI 运行时或模型资产不完整：业务功能可正常使用，AI 问答/检索会明确报错；准备方法见 RUNBOOK 1.8。"
    }
}

if ($startWeb) {
    $webModules = Join-Path $repoRoot 'frontend\node_modules'
    if (-not (Test-Path -LiteralPath $webModules)) {
        Write-Error "前端依赖还没装：cd frontend; npm install"
        exit 1
    }
}

# ---- 启动后端 ----

if ($startApi) {
    if (Test-PortBusy -Port $apiPort) {
        if (Test-ServiceResponding -Url "http://127.0.0.1:$apiPort/health/live" -Service 'Api') {
            Write-Host "[1/2] 后端已在 $apiPort 运行，跳过"
        } else {
            Write-Error "端口 $apiPort 已被非后端服务占用；请先停止该服务。"
            exit 1
        }
    } else {
        Start-InNewWindow -Script 'run-api.ps1'
        Write-Host "[1/2] 后端已在新窗口启动（uvicorn --reload）"
    }
}

# ---- 启动前端 ----

if ($startWeb) {
    if (Test-PortBusy -Port $webPort) {
        if (Test-ServiceResponding -Url "http://localhost:$webPort/" -Service 'Web') {
            Write-Host "[2/2] 前端已在 $webPort 运行，跳过"
        } else {
            Write-Error "端口 $webPort 已被非前端服务占用；请先停止该服务。"
            exit 1
        }
    } else {
        Start-InNewWindow -Script 'run-web.ps1'
        Write-Host "[2/2] 前端已在新窗口启动（Vite）"
    }
}

# ---- 启动 Agent 任务 Worker（审查添加项 6）----
# 不监听端口，只看进程在不在；重复启动无害（第二个抢不到任务就空转，但会双份巡检），先查一次。
if ($startApi) {
    $workerRunning = Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
        Where-Object { $_.CommandLine -like '*agent_task_worker.py*' }
    if ($workerRunning) {
        Write-Host "Agent 任务 Worker 已在运行，跳过"
    } else {
        Start-InNewWindow -Script 'run-worker.ps1'
        # 2026-12-22 审查 1.4：不能只打印"已启动"—— 新窗口可能因为路径或
        # 依赖问题闪退，而它的输出只在那个窗口里，闪退后什么证据都不剩。
        # 轮询确认进程真的起来并且**站稳**（先见到、隔 1 秒还在，才算活）；
        # 起不来就如实报失败，不再假报成功。
        $workerOk = $false
        $deadline = (Get-Date).AddSeconds(15)
        while ((Get-Date) -lt $deadline) {
            Start-Sleep -Milliseconds 500
            $workerRunning = Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
                Where-Object { $_.CommandLine -like '*agent_task_worker.py*' }
            if (-not $workerRunning) { continue }
            Start-Sleep -Seconds 1
            $workerRunning = Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
                Where-Object { $_.CommandLine -like '*agent_task_worker.py*' }
            if ($workerRunning) { $workerOk = $true; break }
        }
        if ($workerOk) {
            Write-Host "Agent 任务 Worker 已在新窗口启动（队列 + 巡检）"
        } else {
            Write-Error "Agent 任务 Worker 启动失败：15 秒内没看到稳定的 agent_task_worker.py 进程。手动验证：在仓库根跑 pwsh -File scripts\run-worker.ps1，报错会直接显示。"
            exit 1
        }
    }
}

if ($SkipWait) {
    Write-Host ""
    Write-Host "（-SkipWait：没有等待就绪）"
    return
}

# ---- 等就绪 ----

Write-Host ""
Write-Host "等待就绪（最多 $TimeoutSeconds 秒）…"

$apiOk = if ($startApi) { Wait-HttpOk -Url "http://127.0.0.1:$apiPort/health/live" -Service 'Api' } else { $null }
# 前端必须用 localhost 而不是 127.0.0.1：Vite 默认只监听 IPv6 的 ::1，
# 用 IPv4 地址探测会一直失败（实测踩过）。
$webOk = if ($startWeb) { Wait-HttpOk -Url "http://localhost:$webPort/" -Service 'Web' } else { $null }

Write-Host ""
if ($startApi) {
    $apiVerdict = if ($apiOk) { "OK" } else { "未就绪 —— 看 logs\run-api.latest.log（失败时会贴在下方）" }
    Write-Host "  后端  http://127.0.0.1:$apiPort/docs          [$apiVerdict]"
}
if ($startWeb) {
    $webVerdict = if ($webOk) { "OK" } else { "未就绪 —— 看 logs\run-web.latest.log（失败时会贴在下方）" }
    Write-Host "  前端  http://localhost:$webPort                [$webVerdict]"
}

# ---- 后端对数据库的真实就绪状态 ----

# 数据库就绪只有在真的起了后端、且后端活着时才查得到
$requestedServicesOk = $true
if ($startApi -and -not $apiOk) { $requestedServicesOk = $false }
if ($startWeb -and -not $webOk) { $requestedServicesOk = $false }
$readyOk = $true
if ($startApi -and $apiOk) {
    try {
        $ready = Invoke-RestMethod -Uri "http://127.0.0.1:$apiPort/health/ready" -TimeoutSec 5
        Write-Host "  数据库连接 ${container} 对应的库          [$($ready.database)]"
        if ($ready.database -ne 'up') {
            $readyOk = $false
            Write-Host ""
            Write-Host "  数据库不可用 —— 跑一次 .\scripts\dev-up.ps1 后重试。"
        }
    } catch {
        $readyOk = $false
        Write-Host "  数据库连接                               [检查失败：$($_.Exception.Message)]"
    }
}

if (-not ($requestedServicesOk -and $readyOk)) {
    # 子窗口可能闪退或被关掉，报错不能只留在那边：把日志尾部直接贴进主窗口。
    Write-Host ""
    foreach ($log in @($apiLog, $webLog)) {
        if (Test-Path -LiteralPath $log) {
            Write-Host "---- $(Split-Path -Leaf $log) 最后 40 行 ----"
            Get-Content -LiteralPath $log -Tail 40 -ErrorAction SilentlyContinue |
                ForEach-Object { Write-Host $_ }
            Write-Host ""
        }
    }
    Write-Error "启动失败：请求的服务未全部就绪。完整日志在 $logDir。"
    exit 1
}

Write-Host ""
if ($startWeb) {
    Write-Host "浏览器打开：http://localhost:$webPort"
} else {
    Write-Host "接口文档：http://127.0.0.1:$apiPort/docs"
}
Write-Host "（详细步骤见仓库根的「RUNBOOK.md」）"
