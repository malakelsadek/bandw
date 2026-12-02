"""Which apps on this computer used the current network, from Windows' own records. Windows only."""
import json
import os
import pathlib
import re
import subprocess

# shortcut: covers only the network connected right now; list all saved profiles if history across networks matters
SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$net = [Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,ContentType=WindowsRuntime]
$item = [Windows.Networking.Connectivity.AttributedNetworkUsage,Windows.Networking.Connectivity,ContentType=WindowsRuntime]
$null = [Windows.Networking.Connectivity.NetworkUsageStates,Windows.Networking.Connectivity,ContentType=WindowsRuntime]
$profile = $net::GetInternetConnectionProfile()
if (-not $profile) { '[]'; exit }
$op = $profile.GetAttributedNetworkUsageAsync([DateTimeOffset]::FromUnixTimeSeconds($env:BANDW_START),
    [DateTimeOffset]::UtcNow, [Windows.Networking.Connectivity.NetworkUsageStates]::new())
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and
    $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } |
    Select-Object -First 1
$list = [System.Collections.Generic.IReadOnlyList``1].MakeGenericType($item)
$task = $asTask.MakeGenericMethod($list).Invoke($null, @($op))
if (-not $task.Wait(30000)) { throw 'Windows did not answer in time' }
$rows = @(foreach ($u in $task.Result) {
    @{ name = $u.AttributionName; id = $u.AttributionId; down = $u.BytesReceived; up = $u.BytesSent } })
ConvertTo-Json -Compress -InputObject $rows
"""


def tidy(rows, top=10):
    """Merge by app name, heaviest first, the tail folded into one line. Full paths are dropped."""
    totals = {}
    for row in rows:
        name = row.get("name") or pathlib.PureWindowsPath(row.get("id") or "").name or "System and unknown"
        name = re.sub(r"\.exe$|_[a-z0-9]{13}$", "", name, flags=re.I)  # Store apps end in a publisher hash
        entry = totals.setdefault(name.lower(), {"name": name, "down": 0, "up": 0})
        entry["down"] += row["down"]
        entry["up"] += row["up"]
    ranked = sorted((e for e in totals.values() if e["down"] + e["up"]), key=lambda e: -(e["down"] + e["up"]))
    rest = ranked[top:]
    if rest:
        ranked = ranked[:top] + [{"name": f"{len(rest)} other apps", "down": sum(e["down"] for e in rest),
                                  "up": sum(e["up"] for e in rest)}]
    return ranked


def usage(start):
    if os.name != "nt":
        raise OSError("Per-app usage needs Windows.")
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", SCRIPT],
        env={**os.environ, "BANDW_START": str(int(start))}, capture_output=True, timeout=45,
        creationflags=subprocess.CREATE_NO_WINDOW)
    if done.returncode:
        raise OSError(done.stderr.decode(errors="replace").strip()[:300] or "PowerShell failed")
    return tidy(json.loads(done.stdout.decode("utf-8-sig")))
