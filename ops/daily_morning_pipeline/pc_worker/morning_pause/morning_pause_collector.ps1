# morning_pause_collector.ps1 — 새벽 파이프라인(06:00~08:00) 동안 같은 공인 IP의 기존 법원 수집기를 사건 경계에서 멈추고, 끝나면 다시 돌게 한다.
# 대상: 리치빌 2호 DESKTOP-C1QT20P (리치빌 1호와 같은 IP 116.41.118.161). 1호·14호는 교대 스크립트가 있어 morning_pause_alternating.ps1 을 쓴다.
# 사용: powershell -NoProfile -ExecutionPolicy Bypass -File morning_pause_collector.ps1 -Action Place|Release|Safety|Install
#   Place   : 05:45. CASE_BOUNDARY_STOP 을 두고 수집기가 사건 사이에서 끝나기를 기다린다(강제 종료 안 함). 이미 있던 정지 파일은 건드리지 않는다.
#   Release : 08:00. 우리가 둔 정지 파일만 지운다. 감독기 v1.5.0 은 정지 파일이 없어지면 수집기를 다시 켠다(1호 12/29 15:30 확인, 리치빌2는 같은 파일·미관측).
#   Safety  : 08:10. Release 가 안 됐거나 수집기가 안 켜졌으면 정지 파일을 지우고 기존 시작 스크립트로 켠다.
#   Install : 위 세 동작을 05:45 / 08:00 / 08:10 예약 작업으로 등록한다(PC 안에서 독립 실행).
# 수집기·감독기 코드와 기존 파일은 고치거나 지우지 않는다. 우리가 만든 표시 파일만 다룬다.
param(
  [ValidateSet('Place','Release','Safety','Install')][string]$Action = 'Place',
  [string]$OutDir = 'C:\BIDGUARD\collector_out',
  [string]$Launcher = 'C:\BIDGUARD\collector_unified\start_seoul_collector.ps1',
  [int]$WaitMinutes = 14
)
$ErrorActionPreference = 'Continue'
$stop = Join-Path $OutDir 'CASE_BOUNDARY_STOP'
$marker = Join-Path $OutDir 'MORNING_PAUSE_BY_T205'
$log = Join-Path $OutDir 'morning_pause_log.jsonl'

function Write-Log($ev, $detail) {
  $rec = [ordered]@{ ts_kst = (Get-Date).ToString('yyyy-MM-ddTHH:mm:ss+09:00'); pc = $env:COMPUTERNAME; action = $Action; event = $ev; detail = $detail }
  Add-Content -Path $log -Value ($rec | ConvertTo-Json -Compress) -Encoding UTF8
}
function Get-Collectors {
  @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match 'court_collector_comprehensive\.py' })
}
function Start-CollectorIfMissing($why) {
  $c = Get-Collectors
  if ($c.Count -gt 0) { Write-Log 'COLLECTOR_ALREADY_RUNNING' "$why pids=$(($c | ForEach-Object { $_.ProcessId }) -join ',')"; return }
  foreach ($n in @('STOP','STOP_ALL','DRIVER_STOP','PAUSE_COLLECTOR','BLOCK_COOLDOWN','DISK_GUARD_STOP','CASE_BOUNDARY_STOP')) {
    if (Test-Path (Join-Path $OutDir $n)) { Write-Log 'RESTART_SKIPPED_OTHER_STOP_FLAG' "$why flag=$n"; return }
  }
  if (-not (Test-Path $Launcher)) { Write-Log 'RESTART_FAILED_NO_LAUNCHER' "$why $Launcher"; return }
  Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-WindowStyle','Hidden','-File', $Launcher) -WindowStyle Hidden
  Start-Sleep -Seconds 60
  $c2 = Get-Collectors
  Write-Log 'RESTART_LAUNCHER_CALLED' "$why launcher=$Launcher running_after=$($c2.Count)"
}

switch ($Action) {
  'Place' {
    if (Test-Path $stop) {
      Write-Log 'STOP_ALREADY_PRESENT_NOT_OWNED' ((Get-Content $stop -Raw -ErrorAction SilentlyContinue) -replace '\s+', ' ')
    } else {
      Set-Content -Path $stop -Value "morning_pipeline_pause by T-205 $((Get-Date).ToString('yyyy-MM-ddTHH:mm:ss'))" -Encoding UTF8
      Set-Content -Path $marker -Value ((Get-Date).ToString('yyyy-MM-ddTHH:mm:ss')) -Encoding UTF8
      Write-Log 'CASE_BOUNDARY_STOP_PLACED' ''
    }
    $deadline = (Get-Date).AddMinutes($WaitMinutes)
    while ((Get-Date) -lt $deadline) {
      if ((Get-Collectors).Count -eq 0) { break }
      Start-Sleep -Seconds 15
    }
    $left = (Get-Collectors).Count
    if ($left -eq 0) { Write-Log 'COLLECTOR_STOPPED_AT_BOUNDARY' '' } else { Write-Log 'COLLECTOR_STILL_RUNNING_AT_DEADLINE' "count=$left (강제 종료하지 않음)" }
  }
  'Release' {
    if ((Test-Path $marker) -and (Test-Path $stop)) {
      $txt = Get-Content $stop -Raw -ErrorAction SilentlyContinue
      if ($txt -match 'morning_pipeline_pause by T-205') {
        Move-Item -Force $stop (Join-Path $OutDir ("CASE_BOUNDARY_STOP.released_" + (Get-Date).ToString('yyyyMMdd_HHmmss')))
        Write-Log 'CASE_BOUNDARY_STOP_RELEASED' ''
      } else { Write-Log 'STOP_NOT_OURS_LEFT' '' }
    } else { Write-Log 'NOTHING_TO_RELEASE' "marker=$(Test-Path $marker) stop=$(Test-Path $stop)" }
    Start-Sleep -Seconds 90
    Start-CollectorIfMissing 'after_release'
    if ((Get-Collectors).Count -gt 0 -and (Test-Path $marker)) { Move-Item -Force $marker (Join-Path $OutDir ("MORNING_PAUSE_BY_T205.done_" + (Get-Date).ToString('yyyyMMdd_HHmmss'))) }
  }
  'Safety' {
    if ((Test-Path $marker) -and (Test-Path $stop)) {
      $txt = Get-Content $stop -Raw -ErrorAction SilentlyContinue
      if ($txt -match 'morning_pipeline_pause by T-205') {
        Move-Item -Force $stop (Join-Path $OutDir ("CASE_BOUNDARY_STOP.safety_" + (Get-Date).ToString('yyyyMMdd_HHmmss')))
        Write-Log 'SAFETY_RELEASED_STOP' ''
      }
    }
    Start-Sleep -Seconds 90
    Start-CollectorIfMissing 'safety_0810'
    if ((Get-Collectors).Count -gt 0 -and (Test-Path $marker)) { Move-Item -Force $marker (Join-Path $OutDir ("MORNING_PAUSE_BY_T205.done_" + (Get-Date).ToString('yyyyMMdd_HHmmss'))) }
  }
  'Install' {
    $self = $MyInvocation.MyCommand.Path
    foreach ($t in @(@('T205_MorningPause_0545','Place','05:45'), @('T205_MorningPause_0800','Release','08:00'), @('T205_MorningPause_0810','Safety','08:10'))) {
      $arg = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$self`" -Action $($t[1]) -OutDir `"$OutDir`" -Launcher `"$Launcher`""
      $a = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $arg
      $trg = New-ScheduledTaskTrigger -Daily -At $t[2]
      Register-ScheduledTask -TaskName $t[0] -Action $a -Trigger $trg -Force | Out-Null
      Write-Log 'TASK_REGISTERED' "$($t[0]) $($t[2])"
    }
  }
}
