# run_shard_pc.ps1 — PC에서 자기 IP 몫의 5차(문건·송달·기일)를 법원별로 조회한다. run_shard.py 를 부른다.
# 사용: powershell -NoProfile -ExecutionPolicy Bypass -File run_shard_pc.ps1 -Shard RICH1 [-After08] [-DryRun]
param(
  [Parameter(Mandatory=$true)][ValidateSet('HO1','RICH1','BOX')][string]$Shard,
  [string]$Date = '2026-12-30',
  [string]$Root = 'C:\Users\user\pc_worker_t205',
  [switch]$After08,
  [switch]$DryRun
)
$ErrorActionPreference = 'Continue'
$plan = Join-Path $Root ("assign_3ip_morning_" + $Date + ".json")
$work = Join-Path $Root ("morning_" + $Date)
$baseline = Join-Path $Root 'baseline_docs_state.json'
New-Item -ItemType Directory -Force -Path $work | Out-Null
$py = 'python'
if (Test-Path 'C:\Python314\python.exe') { $py = 'C:\Python314\python.exe' }
$args2 = @((Join-Path $Root 'run_shard.py'), '--plan', $plan, '--shard', $Shard, '--date', $Date, '--work-dir', $work, '--deadline', '07:45', '--python', $py)
if (Test-Path $baseline) { $args2 += @('--baseline', $baseline) }
if ($After08) { $args2 += '--after08' }
if ($DryRun) { $args2 += '--dry-run' }
& $py @args2 *> (Join-Path $work ("run_shard_" + $Shard + "_" + (Get-Date).ToString('yyyyMMdd_HHmmss') + ".log"))
exit $LASTEXITCODE
