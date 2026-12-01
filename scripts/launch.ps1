# Starts the Taha Clinic API and web servers fully detached from the terminal that ran "clinic".
# Processes created through WMI are not part of the terminal's process tree / job object, so they keep
# running after the "clinic" command finishes or its terminal window (e.g. VS Code) is closed.
param([Parameter(Mandatory = $true)][string]$Root)

$scripts = Join-Path $Root 'scripts'
$logs = Join-Path $Root 'logs'
New-Item -ItemType Directory -Force $logs | Out-Null

foreach ($name in 'backend', 'frontend') {
    $log = Join-Path $logs "$name.log"
    $cmd = "cmd.exe /c run-$name.cmd bg > `"$log`" 2>&1"
    $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create `
        -Arguments @{ CommandLine = $cmd; CurrentDirectory = $scripts }
    if ($r.ReturnValue -ne 0) {
        Write-Host "Could not start the $name (error $($r.ReturnValue))."
        exit 1
    }
}
exit 0
