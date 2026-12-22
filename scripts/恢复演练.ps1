<#
.SYNOPSIS
    恢复演练：把一份备份**真的恢复进一个临时库**，量出耗时，然后删掉。

.DESCRIPTION
    **备份没恢复过就等于没有备份。** 本脚本回答三个只有真做一遍才知道的问题：

        1. 这份备份**能用吗**（不是"文件在"，而是"恢复得进去"）？
        2. 恢复**要多久**（RTO 的实测下界，不再是拍脑袋）？
        3. 恢复出来的**数据和源库对得上吗**（表数、关键表行数）？

    ============================ 三条纪律 ============================
    ① **绝不恢复进正是那个库**：脚本拒绝 `-TargetDb` 等于源库名，防止手滑。
       演练用的是 `{源库}_restore_check_{时间戳}`，跑完一律 DROP。
    ② **回读用 `-tAc` 单条查询**，把 `psql` 的输出当**数据**处理；
       恢复本身用 `-v ON_ERROR_STOP=1` —— 那里要的是"出错就停"。
       两种场景要的是相反的语义，所以分成两次调用。
    ③ **原库是只读的**：本脚本对源库只做 SELECT（数行数），
       所有写操作都发生在临时库上。

.PARAMETER BackupFile
    要演练的备份文件（`备份数据库.ps1` 的产物，`.sql.gz`）。不传就取备份目录里最新的一份。

.PARAMETER BackupDir
    备份目录，默认仓库根 backups\（只在不传 -BackupFile 时用）。

.PARAMETER Database
    源库名，默认 `procurement`。**它同时是要核对行数的库。**

.PARAMETER KeepDrill
    演练结束后**保留**临时库（排查用）。默认删掉。

.PARAMETER Pitr
    走**时间点恢复（PITR）**演练，而不是整库还原：`pg_basebackup` 取基础备份 →
    写入两个标记行 → 切一次 WAL 并等它归档 → 把基础备份恢复到指定时间点（临时实例 5433 端口）
    → 断言"目标时间之前的那行在、之后的那行不在"。跑完删掉临时实例，**不碰源库数据**。

.EXAMPLE
    .\scripts\恢复演练.ps1

.EXAMPLE
    .\scripts\恢复演练.ps1 -BackupFile D:\procurement-app\backups\procurement-20261015T130312Z.sql.gz

.EXAMPLE
    .\scripts\恢复演练.ps1 -Pitr

.NOTES
    会 CREATE / DROP 一个临时数据库（整库还原模式），或占一个临时端口/数据目录（PITR 模式）；
    **不碰源库的数据**，不删任何备份文件。PITR 模式额外写一张 `pitr_probe` 表（演练后可留着，
    它只有两行标记；`testdata_cleanup.py` 不管它）。
#>
[CmdletBinding()]
param(
    [string]$BackupFile,

    [string]$BackupDir = '',

    [string]$Database = 'procurement',

    [string]$Container = 'procurement-db',

    [string]$User = 'app',

    [switch]$KeepDrill,

    [switch]$Pitr
)

$ErrorActionPreference = 'Stop'

# 未显式给 -BackupDir 时取仓库根 backups\（与备份数据库.ps1 的默认落点一致）
if (-not $BackupDir) {
    $BackupDir = Join-Path (Split-Path -Parent $PSScriptRoot) 'backups'
}

function Invoke-Psql {
    param([Parameter(Position = 0)][string]$Sql, [string]$DbName = 'postgres', [switch]$StopOnError)
    # ⚠️ 不叫 `$args`：那是 PowerShell 的自动变量（本仓库守则里点过名）。
    # ⚠️ 两个分支的**语义必须相反**：
    #    `-tAc` 用于**回读**（把输出当数据，不加 ON_ERROR_STOP）
    #    `-v ON_ERROR_STOP=1 -f` 用于**恢复**（出错必须停，否则会"恢复了一半还说成功"）
    #    用 `-f 文件` 而不是 `\i` 反斜杠命令：后者是交互式元命令，
    #    经 `-c` / 管道传入时行为依赖上下文，不如参数可靠。
    $argv = if ($StopOnError) {
        @('exec', $Container, 'psql', '-U', $User, '-d', $DbName, '-v', 'ON_ERROR_STOP=1', '-q', '-f', $Sql)
    } else {
        @('exec', $Container, 'psql', '-U', $User, '-d', $DbName, '-tAc', $Sql)
    }
    $out = & docker @argv 2>&1
    return @{ Code = $LASTEXITCODE; Out = $out }
}

# ---- 前置检查 ----
$state = docker inspect $Container --format '{{.State.Status}}' 2>&1
if ($LASTEXITCODE -ne 0 -or $state -notmatch 'running') {
    throw "容器 $Container 不在运行（状态：$state）。先跑 .\scripts\dev-up.ps1"
}

# ═══════════════════════════════════════════════════════════════════════════
#  PITR 演练（-Pitr）：基础备份 + WAL 归档 → 恢复到指定时间点 → 断言
# ═══════════════════════════════════════════════════════════════════════════
function Invoke-PitrDrill {
    param([string]$Stamp)

    # 为什么要生成一个 bash 脚本送进容器，而不是在 PowerShell 里拼 docker exec：
    # 这段流程有嵌套引号、`%f`/`%p`、heredoc 与 `trap`，在 PowerShell 里拼会被
    # 反引号与双引号吃掉几层（本仓库 MAP.md 第七节点过名）。脚本文件是**唯一**
    # 能让"容器里真正执行的那段命令"可读、可 diff 的形式。
    $bash = @'
set -eu

STAMP="$1"
PORT=5433
BASE="/tmp/pitr-base-$STAMP"
SOCK="/tmp/pitr-sock-$STAMP"
LOG="/tmp/pitr-$STAMP.log"
ARCHIVE=/var/lib/postgresql/archive

q() { psql -U app -d procurement -tAc "$1"; }

cleanup() {
  if [ -f "$BASE/postmaster.pid" ]; then
    pg_ctl -D "$BASE" -m immediate stop >/dev/null 2>&1 || true
  fi
  rm -rf "$BASE" "$SOCK"
}
trap cleanup EXIT

ARCH=$(q "show archive_mode")
[ "$ARCH" = "on" ] || { echo "PITR_FAIL 归档没开（archive_mode=$ARCH）：先按 RUNBOOK 第 2.8 节打开"; exit 1; }
echo "PITR_ARCHIVE_MODE=$ARCH"

# ---- 1) 基础备份（流式 WAL，-Xs）----
rm -rf "$BASE"; mkdir -p "$SOCK"
pg_basebackup -D "$BASE" -Fp -Xs -c fast -U app -h /var/run/postgresql >/dev/null 2>&1 \
  || { echo "PITR_FAIL pg_basebackup 失败"; exit 1; }
echo "PITR_BASE_MB=$(du -sm "$BASE" | cut -f1)"

# ---- 2) 两个标记：before 在目标时间之前，after 在之后 ----
q "create table if not exists pitr_probe(id bigserial primary key, label text not null, at timestamptz not null default clock_timestamp())" >/dev/null
q "truncate pitr_probe" >/dev/null
q "insert into pitr_probe(label) values ('before')" >/dev/null
TARGET=$(q "select clock_timestamp()")
sleep 1
q "insert into pitr_probe(label) values ('after')" >/dev/null

# ---- 3) 切 WAL 并等它归档（否则恢复时读不到目标时间点所在的那一段）----
COUNT0=$(q "select archived_count from pg_stat_archiver")
q "select pg_switch_wal()" >/dev/null
COUNT=$COUNT0
for _ in $(seq 1 120); do
  COUNT=$(q "select archived_count from pg_stat_archiver")
  [ "$COUNT" -gt "$COUNT0" ] && break
  sleep 0.5
done
[ "$COUNT" -gt "$COUNT0" ] || { echo "PITR_FAIL WAL 没有归档（archived_count 停在 $COUNT0）"; exit 1; }
echo "PITR_ARCHIVED_COUNT=$COUNT"

# ---- 4) 配置"恢复到 TARGET 为止，到了就 promote" ----
{
  echo "restore_command = 'cp $ARCHIVE/%f %p'"
  echo "recovery_target_time = '$TARGET'"
  echo "recovery_target_action = 'promote'"
} >> "$BASE/postgresql.auto.conf"
touch "$BASE/recovery.signal"

# ---- 5) 起临时实例（5433 端口 + 独立 socket 目录，不碰源库）----
pg_ctl -D "$BASE" -l "$LOG" -o "-p $PORT -k $SOCK" -w -t 90 start >/dev/null 2>&1 \
  || { echo "PITR_FAIL 临时实例没起来"; tail -n 20 "$LOG"; exit 1; }

INREC="t"
for _ in $(seq 1 120); do
  INREC=$(psql -h "$SOCK" -p "$PORT" -U app -d procurement -tAc "select pg_is_in_recovery()" 2>/dev/null || echo t)
  [ "$INREC" = "f" ] && break
  sleep 0.5
done

# ---- 6) 断言：目标之前那行在、之后那行不在 ----
LABELS=$(psql -h "$SOCK" -p "$PORT" -U app -d procurement -tAc \
  "select coalesce(string_agg(label, ',' order by id), '') from pitr_probe" 2>/dev/null || echo "QUERY_FAILED")
AFTERS=$(psql -h "$SOCK" -p "$PORT" -U app -d procurement -tAc \
  "select count(*) from pitr_probe where label='after'" 2>/dev/null || echo -1)

echo "PITR_TARGET=$TARGET"
echo "PITR_IN_RECOVERY=$INREC"
echo "PITR_LABELS=$LABELS"
echo "PITR_AFTER_ROWS=$AFTERS"
echo "PITR_LOG_TAIL=$(tail -n 4 "$LOG" | tr '\n' ' ' | tr -d '\r')"

[ "$LABELS" = "before" ] && [ "$AFTERS" = "0" ] && [ "$INREC" = "f" ]
'@

    # ⚠️ 必须是 LF：容器里是 sh，CRLF 会让每行末尾带 \r（`set -eu\r` 直接报错）。
    $bash = $bash.Replace("`r`n", "`n")
    $hostPath = Join-Path ([System.IO.Path]::GetTempPath()) "pitr-drill-$Stamp.sh"
    Set-Content -LiteralPath $hostPath -Value $bash -NoNewline -Encoding utf8NoBOM
    $inPath = "/tmp/pitr-drill-$Stamp.sh"

    docker cp $hostPath "${Container}:${inPath}"
    if ($LASTEXITCODE -ne 0) { throw "docker cp 失败：$hostPath" }

    Write-Host '---- PITR 演练输出 ----'
    try {
        $out = docker exec -u postgres $Container sh $inPath $Stamp 2>&1
        $code = $LASTEXITCODE
    }
    finally {
        docker exec $Container rm -f $inPath 2>&1 | Out-Null
        Remove-Item -LiteralPath $hostPath -ErrorAction SilentlyContinue
    }
    $out | ForEach-Object { Write-Host "  $_" }

    $labels = ($out | Where-Object { $_ -like 'PITR_LABELS=*' }) -replace '^PITR_LABELS=', ''
    $afterRows = ($out | Where-Object { $_ -like 'PITR_AFTER_ROWS=*' }) -replace '^PITR_AFTER_ROWS=', ''
    $inRec = ($out | Where-Object { $_ -like 'PITR_IN_RECOVERY=*' }) -replace '^PITR_IN_RECOVERY=', ''

    return [pscustomobject]@{
        Code      = $code
        Labels    = "$labels"
        AfterRows = "$afterRows"
        InRecovery = "$inRec"
        Ok        = ($code -eq 0 -and "$labels".Trim() -eq 'before' -and "$afterRows".Trim() -eq '0' -and "$inRec".Trim() -eq 'f')
    }
}

if ($Pitr) {
    $stamp = (docker exec $Container date -u '+%Y%m%dT%H%M%SZ' 2>&1).Trim()
    Write-Host ''
    Write-Host '================ PITR 演练（基础备份 + WAL 归档 → 恢复到时间点）================'
    Write-Host "标记时间点之后插入的那行**必须不在**，之前的那行**必须在**。"
    Write-Host ''
    $r = Invoke-PitrDrill -Stamp $stamp
    Write-Host ''
    if ($r.Ok) {
        Write-Host '✅ PITR 演练通过：恢复到指定时间点后，只有 `before` 在、`after` 不在，实例已 promote（pg_is_in_recovery=f）'
        exit 0
    }
    Write-Host ("❌ PITR 演练失败：labels={0} after_rows={1} in_recovery={2} exit={3}" -f $r.Labels, $r.AfterRows, $r.InRecovery, $r.Code)
    exit 1
}

if (-not $BackupFile) {
    $latest = Get-ChildItem -LiteralPath $BackupDir -Filter "$Database-*.sql.gz" -File -ErrorAction SilentlyContinue |
        Sort-Object Name -Descending | Select-Object -First 1
    if (-not $latest) { throw "备份目录里没有 $Database-*.sql.gz：$BackupDir（先跑 .\scripts\备份数据库.ps1）" }
    $BackupFile = $latest.FullName
    Write-Host "未指定 -BackupFile，取最新一份：$($latest.Name)"
}
if (-not (Test-Path -LiteralPath $BackupFile)) { throw "备份文件不存在：$BackupFile" }

$stamp = (docker exec $Container date -u '+%Y%m%dT%H%M%SZ' 2>&1).Trim()
# ⚠️ **必须转小写**（实测踩到）：PostgreSQL 把**未加引号**的标识符折成小写，
#    所以 `CREATE DATABASE x_check_20261015T1303Z` 建出来的是 `x_check_20261015t1303z`，
#    而随后用原样大小写去连 → `FATAL: database "…Z" does not exist`。
#    报错指向"库不存在"，看起来像建库没成功，其实是**大小写不匹配**。
$targetDb = ("${Database}_restore_check_$stamp").ToLowerInvariant()
if ($targetDb -eq $Database) { throw "临时库名与源库相同，拒绝执行" }

$inContainer = "/tmp/dsh-restore-$stamp.sql.gz"
$drillName = Split-Path -Leaf $BackupFile
$drillSize = (Get-Item -LiteralPath $BackupFile).Length

Write-Host ''
Write-Host '================ 恢复演练 ================'
Write-Host "备份文件 : $drillName（$(if ($drillSize -ge 1KB) { '{0:N1} KB' -f ($drillSize/1KB) } else { "$drillSize 字节" })）"
Write-Host "临时库   : $targetDb"
Write-Host ''

# ---- 1) 拷进容器并解压（管道发生在容器内部）----
docker cp $BackupFile "${Container}:${inContainer}"
if ($LASTEXITCODE -ne 0) { throw "docker cp 失败" }
$plain = $inContainer -replace '\.gz$', ''
docker exec $Container sh -c "set -e; gzip -dc $inContainer > $plain"
if ($LASTEXITCODE -ne 0) { throw "解压失败：$inContainer" }

# ---- 建临时库 ----
# ⚠️ 全部用具名 `-Sql`：本脚本第一版写成位置参数，结果 `Invoke-Psql $plain`
#    把解压出来的 SQL 路径绑到了**脚本自己的** `-BackupFile` 上（同名参数遮蔽），
#    于是建库没建、恢复报"database does not exist"。**别用位置参数调它。**
$r = Invoke-Psql -Sql "DROP DATABASE IF EXISTS $targetDb"
$r = Invoke-Psql -Sql "CREATE DATABASE $targetDb"
if ($r.Code -ne 0) { throw "建库失败：$($r.Out -join "`n")" }
Write-Host "已建临时库：$targetDb"

# 从这里开始，任何失败都要把临时库收掉 —— 否则库里会攒下一堆 `_restore_check_*`
# ⚠️ 核对失败**必须**改退出码：自动化（RUNBOOK 的 14 步回归、定时演练）按退出码判定，
#    "打印 ❌ 然后退出 0" 会把不完整的恢复当成通过。
$script:drillFailed = $false
try {
    # ---- 3) 恢复（计时）----
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $r = Invoke-Psql -Sql $plain -DbName $targetDb -StopOnError
    $sw.Stop()
    if ($r.Code -ne 0) { throw "恢复失败（退出码 $($r.Code)）：`n$($r.Out -join "`n")" }
    Write-Host ("恢复完成，耗时 {0:N1} 秒" -f $sw.Elapsed.TotalSeconds)

    # ---- 4) 核对：这是演练与"只是看了眼文件"的分界线 ----
    $q = "select count(*) from information_schema.tables where table_schema='public' and table_type='BASE TABLE'"
    $tables = (Invoke-Psql -Sql $q -DbName $targetDb).Out
    $srcTables = (Invoke-Psql -Sql $q -DbName $Database).Out

    $checkTables = @('purchase_requests', 'purchase_items', 'approval_flows', 'approval_tasks',
                     'budgets', 'budget_transactions', 'request_events', 'idempotency_records',
                     'knowledge_docs', 'knowledge_chunks', 'chat_messages', 'users')
    $rows = foreach ($t in $checkTables) {
        $a = (Invoke-Psql -Sql "select count(*) from $t" -DbName $targetDb).Out
        $b = (Invoke-Psql -Sql "select count(*) from $t" -DbName $Database).Out
        [pscustomobject]@{ 表 = $t; 演练库 = "$a".Trim(); 源库 = "$b".Trim(); 一致 = ("$a".Trim() -eq "$b".Trim()) }
    }

    Write-Host ''
    Write-Host '---- 结构核对 ----'
    $structureOk = ("$tables".Trim() -eq "$srcTables".Trim())
    Write-Host ("public 表数：演练库 {0} / 源库 {1}  {2}" -f "$tables".Trim(), "$srcTables".Trim(),
        $(if ($structureOk) { '✅' } else { '❌ 不一致' }))
    Write-Host ''
    Write-Host '---- 关键表行数核对 ----'
    $rows | Format-Table -AutoSize
    $bad = @($rows | Where-Object { -not $_.一致 })
    if ($bad.Count -eq 0) {
        Write-Host "✅ 12 张关键表行数全部一致"
    } else {
        Write-Host "❌ 有 $($bad.Count) 张表行数不一致：$(($bad.表) -join ', ')"
    }
    if (-not $structureOk -or $bad.Count -gt 0) { $script:drillFailed = $true }
}
finally {
    # ---- 5) 收尾：无论成功失败都收掉临时库与容器内中转文件 ----
    if ($KeepDrill -and $?) {
        Write-Host ''
        Write-Host "已保留临时库（-KeepDrill）：$targetDb"
        Write-Host "用完删掉：docker exec $Container psql -U $User -d postgres -c `"DROP DATABASE $targetDb`""
    } else {
        $r = Invoke-Psql -Sql "DROP DATABASE IF EXISTS $targetDb"
        if ($r.Code -eq 0) { Write-Host ''; Write-Host "已删除临时库：$targetDb" }
        else { Write-Warning "临时库删除失败，请手工清理：$targetDb" }
    }
    docker exec $Container rm -f $inContainer $plain 2>&1 | Out-Null
}

Write-Host ''
Write-Host '================ 演练结论 ================'
if ($script:drillFailed) {
    Write-Host '❌ 恢复完成，但核对不一致（表数或关键表行数）：这份备份**不能**当作可用的恢复手段，按上面对照排查。'
    exit 1
}
Write-Host ("RTO 实测下界（仅恢复耗时，不含故障发现与切换）：{0:N1} 秒" -f $sw.Elapsed.TotalSeconds)
Write-Host ''
Write-Host '⚠️ 这条路径**不覆盖**：备份文件本身丢失（备份与本机同盘）、增量/时间点恢复。'
Write-Host '   时间点恢复走 `.\scripts\恢复演练.ps1 -Pitr`（需要 WAL 归档，见 RUNBOOK 第 2.8 节）。'
