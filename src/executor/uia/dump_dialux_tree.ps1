# dump_dialux_tree.ps1 - dump the live UIA tree of DIALux's main window.
# Read-only; used to discover the real AutomationId / Name of luminaire-panel
# controls instead of guessing. Run on the user's desktop backend.
param(
    [string]$ProcessName = 'DIALux_x64',
    [int]$TargetPid = 0,
    [string]$OutFile = ''
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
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

# diagnosis: open the luminaire catalog so the placeholder prototypes render in
# the tree. Toggle is idempotent-ish for this button (opens/closes the panel).
try {
    $cc = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty, 'LuminaireCatalogButton')
    $cb = $main.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cc)
    if ($cb -ne $null) {
        try {
            $tp = $cb.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern)
            if ($tp.Current.ToggleState -ne [System.Windows.Automation.ToggleState]::On) { $tp.Toggle() }
        } catch { }
        Start-Sleep -Milliseconds 1500
    }
} catch { }

$COND = [System.Windows.Automation.Condition]::TrueCondition
$all = $main.FindAll([System.Windows.Automation.TreeScope]::Descendants, $COND)
$lines = New-Object System.Collections.Generic.List[string]
$lines.Add(('PID=' + $proc.Id + ' MAIN_NAME=' + $main.Current.Name))
for ($i = 0; $i -lt $all.Count; $i++) {
    $e = $all.Item($i)
    $id = ''; $name = ''; $ct = ''; $en = ''; $sel = ''
    try { $id = [string]$e.Current.AutomationId } catch { }
    try { $name = [string]$e.Current.Name } catch { }
    try { $ct = [string]$e.Current.ControlType.ProgrammaticName } catch { }
    try { $en = [string]$e.Current.IsEnabled } catch { }
    try {
        $p = $e.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern)
        $sel = [string]$p.Current.IsSelected
    } catch { }
    # keep it compact: skip empty rows
    if ($id -eq '' -and $name -eq '') { continue }
    $name = $name -replace '[\r\n\t]', ' '
    $lines.Add(('ID=' + $id + ' | NAME=' + $name + ' | TYPE=' + $ct + ' | EN=' + $en + ' | SEL=' + $sel))
}
$out = $lines -join "`n"
if ($OutFile -ne '') {
    [System.IO.File]::WriteAllText($OutFile, $out, [System.Text.Encoding]::UTF8)
}
Write-Output $out
