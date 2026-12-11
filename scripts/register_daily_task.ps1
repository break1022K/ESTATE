<#
.SYNOPSIS
  ESTATE 중앙 PostgreSQL DB 매일 오전 09:00 자동 최신화 Windows 작업 스케줄러 등록 스크립트

.DESCRIPTION
  1) 매일 오전 09:00 정각 자동 실행
  2) 강의실 PC가 09:00에 꺼져 있다가 늦게 켜진 경우를 대비해:
     - StartWhenAvailable ("예약된 시작 시간을 놓친 경우 가능한 한 빨리 작업 실행") 활성화
     - 사용자 로그온(AtLogOn) 트리거 추가 (--skip-if-ran-today 로 하루 1회만 실행 보장)

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\register_daily_task.ps1
#>

$ErrorActionPreference = "Stop"

$TaskName = "ESTATE_Daily_DB_Sync_0900"
$RootDir = Split-Path -Parent $PSScriptRoot
$ScriptPath = Join-Path $PSScriptRoot "06_daily_sync.py"
$PythonExe = (Get-Command python).Source

Write-Host "Python 경로 : $PythonExe"
Write-Host "스크립트 경로: $ScriptPath"

$Action = New-ScheduledTaskAction `
    -Execute $PythonExe `
    -Argument "`"$ScriptPath`" --skip-if-ran-today" `
    -WorkingDirectory $RootDir

$TriggerDaily = New-ScheduledTaskTrigger -Daily -At "09:00"
$TriggerLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME

$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger @($TriggerDaily, $TriggerLogon) `
    -Settings $Settings `
    -Description "ESTATE 제주 부동산 DB 매일 09:00 증분 최신화 (최근 3개월 실거래 + 동네 이슈 뉴스)" `
    -Force | Out-Null

Write-Host "등록 완료: Windows 작업 스케줄러 [$TaskName] (매일 09:00 + 부팅 로그온 시 당일 미실행분 자동 실행)"
Get-ScheduledTask -TaskName $TaskName | Select-Object TaskName, State
