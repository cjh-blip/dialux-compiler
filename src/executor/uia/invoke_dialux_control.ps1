# invoke_dialux_control.ps1 - find a control by AutomationId and Toggle/Invoke it.
# Read-only-ish (only opens/clicks the named control). For diagnosis.
param(
    [string]$ProcessName = 'DIALux_x64',
    [int]$TargetPid = 0,
    [string]$AutomationId = '',
    [switch]$Toggle
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
if ($TargetPid -gt 0) {
    $proc = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
} else {
    $proc = Get-Process -Name $ProcessName -ErrorAction SilentlyContinue | Select-Object -First 1
}
if ($proc -eq $null) { Write-Output 'NO_PROCESS'; exit 1 }
$root = [System.Windows.Automation.AutomationElement]::RootElement
$pc = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $proc.Id)
$main = $null; $mainArea = 0.0
$kids = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $pc)
for ($ki = 0; $ki -lt $kids.Count; $ki++) {
    $ke = $kids.Item($ki)
    try {
        $kr = $ke.Current.BoundingRectangle
        $ka = [double]$kr.Width * [double]$kr.Height
        if ($ka -gt $mainArea) { $mainArea = $ka; $main = $ke }
    } catch { }
}
if ($main -eq $null) { Write-Output 'NO_MAIN'; exit 1 }
$c = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $AutomationId)
$e = $main.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $c)
if ($e -eq $null) { Write-Output ('NOT_FOUND ' + $AutomationId); exit 1 }
if ($Toggle) {
    try {
        $tp = $e.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern)
        $tp.Toggle()
        Write-Output ('TOGGLED ' + $AutomationId + ' state=' + $tp.Current.ToggleState)
    } catch {
        Write-Output ('TOGGLE_PATTERN_MISSING ' + $AutomationId + ' ' + $_.Exception.Message)
        exit 1
    }
} else {
    try {
        $ip = $e.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
        $ip.Invoke()
        Write-Output ('INVOKED ' + $AutomationId)
    } catch {
        Write-Output ('INVOKE_PATTERN_MISSING ' + $AutomationId + ' ' + $_.Exception.Message)
        exit 1
    }
}
