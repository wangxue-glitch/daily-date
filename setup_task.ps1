# 注册 Windows 计划任务：网关日报-静态站
# 用法（在本仓库目录）：
#   powershell -ExecutionPolicy Bypass -File .\setup_task.ps1
# 可选参数：
#   -PythonExe "C:\...\python.exe"
#   -At "07:30"

param(
    [string]$PythonExe = "",
    [string]$At = "07:30"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Script = Join-Path $Root "build_gateway_daily_report.py"

if (-not (Test-Path $Script)) {
    throw "找不到脚本: $Script"
}

if (-not $PythonExe) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $PythonExe = $cmd.Source }
}
if (-not $PythonExe -or -not (Test-Path $PythonExe)) {
    $fallback = Join-Path $env:LOCALAPPDATA "Programs\Python\Python314\python.exe"
    if (Test-Path $fallback) { $PythonExe = $fallback }
}
if (-not $PythonExe -or -not (Test-Path $PythonExe)) {
    throw "找不到 python.exe，请用 -PythonExe 指定"
}

$TaskName = "网关日报-静态站"
$action = New-ScheduledTaskAction -Execute $PythonExe -Argument "`"$Script`"" -WorkingDirectory $Root
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
$info = Get-ScheduledTaskInfo -TaskName $TaskName
$task = Get-ScheduledTask -TaskName $TaskName

Write-Host "已注册: $TaskName"
Write-Host "  Python : $PythonExe"
Write-Host "  Script : $Script"
Write-Host "  WorkDir: $Root"
Write-Host "  每天   : $At  StartWhenAvailable=$($task.Settings.StartWhenAvailable)"
Write-Host "  NextRun: $($info.NextRunTime)"

# 周报示例（默认不注册；需要时取消注释并改时间）
# $WeekScriptArgs = "`"$Script`" --week-end"
# 每周一 08:15 跑「上一个完整周一～周日」需外包一层：先算上周日再传 --week-end
# 简单做法：每周一手工
#   python build_gateway_daily_report.py --week-end YYYY-MM-DD
