# morning_pause_alternating.ps1 — 1호·14호 교대 수집(ip_alternator.ps1) PC용 새벽 정지·재시작.
# 23시 이후 한 번에 설치하도록 준비만 한 파일이다. 이 작업에서는 1호·14호에 올리거나 실행하지 않았다.
# 교대 스크립트는 자기 차례가 되면 CASE_BOUNDARY_STOP 을 지운다. 그래서 수집기가 사건 경계에서 멈춘 것을 확인한 뒤
# TRIAL_OVERRIDE_STOP 을 둔다. 교대 스크립트는 TRIAL_OVERRIDE_STOP 이 있으면 차례와 상관없이 멈춤을 유지한다.
# 주의: TRIAL_OVERRIDE_STOP 은 수집기를 강제 종료(Stop-CollectorHard)하므로, 반드시 수집기가 끝난 뒤에만 둔다.
# 사용: -Action Place|Release|Safety|Install  -Role 1ho|14ho
param(
  [ValidateSet('Place','Release','Safety','Install')][string]$Action = 'Place',
  [Parameter(Mandatory=$true)][ValidateSet('1ho','14ho')][string]$Role,
  [string]$OutDir = 'C:\BIDGUARD\collector_out',
  [int]$WaitMinutes = 14
)
$ErrorActionPreference = 'Continue'
$stop = Join-Path $OutDir 'CASE_BOUNDARY_STOP'
$override = Join-Path $OutDir 'TRIAL_OVERRIDE_STOP'
$marker = Join-Path $OutDir 'MORNING_PAUSE_BY_T205'
$log = Join-Path $OutDir 'morning_pause_log.jsonl'
function Write-Log($ev, $detail) {
  $rec = [ordered]@{ ts_kst = (Get-Date).ToString('yyyy-MM-ddTHH:mm:ss+09:00'); pc = $env:COMPUTERNAME; role = $Role; action = $Action; event = $ev; detail = $detail }
  Add-Content -Path $log -Value ($rec | ConvertTo-Json -Compress) -Encoding UTF8
}
function Get-Collectors {
  @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match 'court_collector_comprehensive\.py' })
}
function Test-AlternatorRunning {
  @(Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match 'ip_alternator\.ps1' }).Count -gt 0
}
switch ($Action) {
  'Place' {
    if (Test-Path $stop) { Write-Log 'STOP_ALREADY_PRESENT' '' }
    else {
      Set-Content -Path $stop -Value "morning_pipeline_pause by T-205 $((Get-Date).ToString('yyyy-MM-ddTHH:mm:ss'))" -Encoding UTF8
      Write-Log 'CASE_BOUNDARY_STOP_PLACED' ''
    }
    Set-Content -Path $marker -Value ((Get-Date).ToString('yyyy-MM-ddTHH:mm:ss')) -Encoding UTF8
    $deadline = (Get-Date).AddMinutes($WaitMinutes)
    while ((Get-Date) -lt $deadline) {
      if ((Get-Collectors).Count -eq 0) { break }
      Start-Sleep -Seconds 10
    }
    $left = (Get-Collectors).Count
    if ($left -eq 0) { Write-Log 'COLLECTOR_STOPPED_AT_BOUNDARY' '' } else { Write-Log 'COLLECTOR_STILL_RUNNING_AT_DEADLINE' "count=$left" }
    # 수집기가 끝난 뒤(또는 대기 한도 뒤)에만 교대 정지를 건다. 한도 뒤에도 돌고 있으면 교대의 강제 종료가 일어날 수 있음을 기록한다.
    if (-not (Test-Path $override)) {
      Set-Content -Path $override -Value "morning_pipeline_pause by T-205" -Encoding UTF8
      Write-Log 'TRIAL_OVERRIDE_STOP_PLACED' "collector_still_running=$left alternator_running=$(Test-AlternatorRunning)"
    } else { Write-Log 'OVERRIDE_ALREADY_PRESENT_NOT_OWNED' '' }
  }
  'Release' {
    if ((Test-Path $marker) -and (Test-Path $override)) {
      $txt = Get-Content $override -Raw -ErrorAction SilentlyContinue
      if ($txt -match 'morning_pipeline_pause by T-205') {
        Move-Item -Force $override (Join-Path $OutDir ("TRIAL_OVERRIDE_STOP.released_" + (Get-Date).ToString('yyyyMMdd_HHmmss')))
        Write-Log 'TRIAL_OVERRIDE_STOP_RELEASED' "alternator_running=$(Test-AlternatorRunning)"
      }
    } else { Write-Log 'NOTHING_TO_RELEASE' '' }
    # 이후 CASE_BOUNDARY_STOP 은 교대 스크립트가 차례 규칙대로 관리하고, 차례가 되면 감독기가 수집기를 다시 켠다.
  }
  'Safety' {
    if (Test-Path $override) {
      $txt = Get-Content $override -Raw -ErrorAction SilentlyContinue
      if ($txt -match 'morning_pipeline_pause by T-205') {
        Move-Item -Force $override (Join-Path $OutDir ("TRIAL_OVERRIDE_STOP.safety_" + (Get-Date).ToString('yyyyMMdd_HHmmss')))
        Write-Log 'SAFETY_RELEASED_OVERRIDE' "alternator_running=$(Test-AlternatorRunning)"
      }
    }
    if (-not (Test-AlternatorRunning)) {
      Write-Log 'ALTERNATOR_NOT_RUNNING' '교대 스크립트가 없으면 CASE_BOUNDARY_STOP 이 남을 수 있음. 우리가 둔 것만 해제'
      if ((Test-Path $marker) -and (Test-Path $stop)) {
        $txt = Get-Content $stop -Raw -ErrorAction SilentlyContinue
        if ($txt -match 'morning_pipeline_pause by T-205') {
          Move-Item -Force $stop (Join-Path $OutDir ("CASE_BOUNDARY_STOP.safety_" + (Get-Date).ToString('yyyyMMdd_HHmmss')))
          Write-Log 'SAFETY_RELEASED_STOP' ''
        }
      }
    }
  }
  'Install' {
    $self = $MyInvocation.MyCommand.Path
    foreach ($t in @(@("T205_MorningPause_0545_$Role",'Place','05:45'), @("T205_MorningPause_0800_$Role",'Release','08:00'), @("T205_MorningPause_0810_$Role",'Safety','08:10'))) {
      $arg = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$self`" -Action $($t[1]) -Role $Role -OutDir `"$OutDir`""
      $a = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $arg
      $trg = New-ScheduledTaskTrigger -Daily -At $t[2]
      Register-ScheduledTask -TaskName $t[0] -Action $a -Trigger $trg -Force | Out-Null
      Write-Log 'TASK_REGISTERED' "$($t[0]) $($t[2])"
    }
  }
}
