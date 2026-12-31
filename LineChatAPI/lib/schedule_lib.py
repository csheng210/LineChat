"""schedule_lib - Windows 工作排程控制 (工作排程設定頁).

白名單四支任務 (LineChat + EPC/mgr 同步), 用 PowerShell 子呼叫:
  - list_schedules(): 一次抓 State/NextRun/LastRun/LastResult/觸發摘要
  - toggle_schedule(): Enable/Disable-ScheduledTask
  - set_schedule_time(): 每日任務改 HH:mm; EPCBookingWatcher 改重複間隔(分鐘)
"""
import json
import re
import subprocess

TASK_NAMES = [
    "EPCBookingWatcher",
    "LineChat-Nightly-Sync",
    "SyncRoomsMgrToEpc",
    "LineChat-PretripNotify",
]

INTERVAL_MIN = 5
INTERVAL_MAX = 240

_LIST_SCRIPT = r"""
[Console]::OutputEncoding=[Text.Encoding]::UTF8
$ErrorActionPreference='Stop'
$names = 'EPCBookingWatcher','LineChat-Nightly-Sync','SyncRoomsMgrToEpc','LineChat-PretripNotify'
$res = foreach ($n in $names) {
  $t = Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue
  if (-not $t) { continue }
  $i = $t | Get-ScheduledTaskInfo
  $trig = $t.Triggers | Select-Object -First 1
  $intervalMin = 0
  if ($trig.Repetition -and $trig.Repetition.Interval) {
    $m = [regex]::Match([string]$trig.Repetition.Interval, 'PT(?:(\d+)H)?(?:(\d+)M)?')
    if ($m.Success) {
      $h = 0; $mi = 0
      if ($m.Groups[1].Value) { $h = [int]$m.Groups[1].Value }
      if ($m.Groups[2].Value) { $mi = [int]$m.Groups[2].Value }
      $intervalMin = $h * 60 + $mi
    }
  }
  $nr = ''
  if ($i.NextRunTime -and $i.NextRunTime.Year -gt 1999) { $nr = $i.NextRunTime.ToString('yyyy-MM-dd HH:mm') }
  $lr = ''
  if ($i.LastRunTime -and $i.LastRunTime.Year -gt 1999) { $lr = $i.LastRunTime.ToString('yyyy-MM-dd HH:mm:ss') }
  [PSCustomObject]@{
    name = $n
    state = [string]$t.State
    enabled = [bool]($t.State -ne 'Disabled')
    nextRun = $nr
    lastRun = $lr
    lastResult = [long]$i.LastTaskResult
    startTime = [string]$trig.StartBoundary
    intervalMin = $intervalMin
  }
}
ConvertTo-Json -InputObject @($res) -Depth 4
"""

_TOGGLE_TMPL = r"""
[Console]::OutputEncoding=[Text.Encoding]::UTF8
$ErrorActionPreference='Stop'
__VERB__ -TaskName '__NAME__' | Out-Null
Write-Output 'OK'
"""

_DAILY_TMPL = r"""
[Console]::OutputEncoding=[Text.Encoding]::UTF8
$ErrorActionPreference='Stop'
$t = Get-ScheduledTask -TaskName '__NAME__'
$trig = $t.Triggers[0]
$sb = [string]$trig.StartBoundary
$m = [regex]::Match($sb, '^(\d{4}-\d{2}-\d{2})T\d{2}:\d{2}:\d{2}')
if (-not $m.Success) { throw "cannot parse StartBoundary: $sb" }
$trig.StartBoundary = $m.Groups[1].Value + 'T__HH__:__MM__:00' + $sb.Substring($m.Length)
Set-ScheduledTask -TaskName '__NAME__' -Trigger $trig | Out-Null
Write-Output 'OK'
"""

_INTERVAL_TMPL = r"""
[Console]::OutputEncoding=[Text.Encoding]::UTF8
$ErrorActionPreference='Stop'
$t = Get-ScheduledTask -TaskName '__NAME__'
$trig = $t.Triggers[0]
$trig.Repetition.Interval = 'PT__N__M'
Set-ScheduledTask -TaskName '__NAME__' -Trigger $trig | Out-Null
Write-Output 'OK'
"""


def _run_ps(script: str, timeout: int = 45):
    p = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True, timeout=timeout, encoding="utf-8", errors="replace")
    return p.returncode, (p.stdout or ""), (p.stderr or "")


def _check(name: str):
    if name not in TASK_NAMES:
        raise ValueError("未知任務: " + name)


def list_schedules():
    rc, out, err = _run_ps(_LIST_SCRIPT)
    if rc != 0:
        raise RuntimeError((err or out).strip()[:500] or ("PowerShell rc=" + str(rc)))
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        raise RuntimeError("PowerShell 輸出非 JSON: " + out[:200])
    if isinstance(data, dict):
        data = [data]
    return data


def toggle_schedule(name: str, enabled: bool):
    _check(name)
    verb = "Enable-ScheduledTask" if enabled else "Disable-ScheduledTask"
    script = _TOGGLE_TMPL.replace("__VERB__", verb).replace("__NAME__", name)
    rc, out, err = _run_ps(script)
    if rc != 0:
        raise RuntimeError((err or out).strip()[:500] or ("PowerShell rc=" + str(rc)))
    return {"name": name, "enabled": enabled}


def set_schedule_time(name: str, value: str):
    _check(name)
    v = (value or "").strip()
    if re.fullmatch(r"\d{1,2}:\d{2}", v):
        hh, mm = v.split(":")
        hh, mm = int(hh), int(mm)
        if hh > 23 or mm > 59:
            raise ValueError("時間超出範圍 (00:00~23:59)")
        script = (_DAILY_TMPL
                  .replace("__NAME__", name)
                  .replace("__HH__", "%02d" % hh)
                  .replace("__MM__", "%02d" % mm))
        kind = "daily"
    elif re.fullmatch(r"\d{1,3}", v):
        n = int(v)
        if n < INTERVAL_MIN or n > INTERVAL_MAX:
            raise ValueError("間隔須為 %d~%d 分鐘" % (INTERVAL_MIN, INTERVAL_MAX))
        script = _INTERVAL_TMPL.replace("__NAME__", name).replace("__N__", str(n))
        kind = "interval"
    else:
        raise ValueError("格式須為 HH:mm (每日任務) 或整數分鐘 (間隔任務)")
    rc, out, err = _run_ps(script)
    if rc != 0:
        raise RuntimeError((err or out).strip()[:500] or ("PowerShell rc=" + str(rc)))
    return {"name": name, "kind": kind, "value": v}