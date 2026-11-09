<#
.SYNOPSIS
    灌入端到端演示数据（批次 A1）：12 条覆盖全状态的采购单。

.DESCRIPTION
    所有数据挂在 DEMO-DEPT / DEMO-CAT / DEMO-SUP-* / demo-* 账号下，
    申请标题统一 DEMO- 前缀。清理只按这些标识删，不碰种子数据与 EVAL- 数据。

    - 默认：已有 DEMO- 申请就跳过；没有才建。
    - -Reset：先清掉 DEMO- 数据，再重建。
    - -Purge：只清理，不重建。

.EXAMPLE
    .\scripts\seed-demo.ps1
    .\scripts\seed-demo.ps1 -Reset
#>
[CmdletBinding()]
param(
    [switch]$Reset,
    [switch]$Purge
)

$ErrorActionPreference = 'Stop'

$backend = Join-Path (Split-Path -Parent $PSScriptRoot) 'backend'
$python = Join-Path $backend '.venv\Scripts\python.exe'

if (-not (Test-Path -LiteralPath $python)) {
    throw "找不到虚拟环境：$python`n先按 README 建 .venv 并安装依赖。"
}

Set-Location $backend
$env:PYTHONUTF8 = '1'

$arguments = @('-m', 'scripts.seed_demo')
if ($Purge) { $arguments += '--purge' }
elseif ($Reset) { $arguments += '--reset' }

& $python @arguments
if ($LASTEXITCODE -ne 0) { throw "seed_demo 失败（exit=$LASTEXITCODE）。" }
