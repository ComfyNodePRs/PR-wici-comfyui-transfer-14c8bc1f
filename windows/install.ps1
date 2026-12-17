# Run in the interactive Windows account that owns the existing ComfyUI tunnel.
param([ValidatePattern('^[a-f0-9]{16,64}$')][string]$Scope)
$ErrorActionPreference = 'Stop'
$name = 'WiCi-ComfyUI-AutoSave'
$node = (Get-Command node.exe -CommandType Application | Select-Object -First 1).Source
$script = Join-Path $PSScriptRoot 'receiver.cjs'
$key = Join-Path $env:LOCALAPPDATA 'WiCi Infer\ComfyTransfer\receiver.key'
if ($Scope) {
  $name += "-$Scope"
  $prefix = Join-Path $env:USERPROFILE ".ssh\wici-comfy\$Scope"
  $key = "$prefix.receiver"
  foreach ($path in @("$prefix.json","$prefix.tunnel","$prefix.hosts",$prefix,"$PSScriptRoot\assets.cjs")) {
    if (!(Test-Path -LiteralPath $path -PathType Leaf)) {throw "Missing profile or transfer file"}
  }
}
if (!(Test-Path $script) -or !(Test-Path (Join-Path $PSScriptRoot 'workflows.cjs')) -or !(Test-Path (Join-Path $PSScriptRoot 'proxy.cjs')) -or !(Test-Path $key)) { throw 'Install the receiver, workflow library and pairing key first.' }
if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) { throw 'Task already installed.' }
if ([int](& $node --version).TrimStart('v').Split('.')[0] -lt 22) { throw 'Node.js 22 or later is required.' }

$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$account = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $sid -LogonType Interactive -RunLevel Limited
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $account
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 30 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable
$command = "& '" + $node.Replace("'", "''") + "' --max-old-space-size=160 '" + $script.Replace("'", "''") + "' $Scope; exit `$LASTEXITCODE"
$action = New-ScheduledTaskAction -Execute "$PSHOME\powershell.exe" -Argument ('-NoProfile -NonInteractive -WindowStyle Hidden -Command "' + $command + '"') -WorkingDirectory $PSScriptRoot
Register-ScheduledTask -TaskName $name -Principal $principal -Trigger $trigger -Settings $settings -Action $action | Out-Null
Start-ScheduledTask -TaskName $name
