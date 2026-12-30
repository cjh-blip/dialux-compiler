## calc.ps1 -- trigger DIALux calculation and wait until it finishes.
##
## ASCII only. Contract with scripts/real_action.py:
##   STEP calc-win    ok|fail <pid=.. frame=..>
##   STEP calc-start  ok|fail <enabled=.. label=..>
##   STEP calc-wait   ok|fail <via=label|result sec=..>
##   STEP calc-save   ok|warn <optional detail>
##   STEP calc-done   ok
##
## Why a separate script instead of reusing ugr.ps1: UGR needs a calculation
## point, a UGR toggle and step/range fields before it can start -- all of that
## is glare-specific. The plain "calculate" step only needs the start button
## plus a completion signal, and the completion logic below is copied verbatim
## from the calibrated ugr.ps1 (label edge OR result panel gains an 'lx' value,
## with a 10 s floor). Do not "simplify" the wait: on evo 14.0 the label NEVER
## flips, so a label-only wait burns the whole budget (measured 2026-10-19).
param(
    [string]$ProcessName = 'DIALux_x64',
    [int]$CalcTimeoutMs = 600000,
    [string]$CalcButtonId = '',
    # >0 = operate on exactly this process (WMI-launched evo has MainWindowHandle=0)
    [int]$TargetPid = 0,
    [switch]$SaveAfter
)
$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

function Emit([string]$name, [string]$status, [string]$detail = '') {
    Write-Output ("STEP {0} {1} {2}" -f $name, $status, $detail)
}
function Fail([string]$name, [string]$detail) {
    Emit $name 'fail' $detail
    exit 1
}

if ($TargetPid -gt 0) {
    $proc = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
    # Stale target pid (a launch that restarted DIALux leaves the old pid behind):
    # fall back to name lookup instead of failing with no-dialux-process.
    if ($proc -eq $null) { $TargetPid = 0 }
}
if ($TargetPid -eq 0) {
    $proc = Get-Process -Name $ProcessName -ErrorAction SilentlyContinue |
            Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
    if ($proc -eq $null) {
        $cands = @(Get-Process -Name $ProcessName -ErrorAction SilentlyContinue)
        if ($cands.Count -gt 0) { $proc = $cands | Select-Object -First 1 }
    }
}
if ($proc -eq $null) { Fail 'calc-win' 'no-dialux-process' }

$root = [System.Windows.Automation.AutomationElement]::RootElement
$pc = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $proc.Id)
$main = $null
$mainArea = 0
$kids = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $pc)
for ($ki = 0; $ki -lt $kids.Count; $ki++) {
    $ke = $kids.Item($ki)
    try {
        $kr = $ke.Current.BoundingRectangle
        $ka = [double]$kr.Width * [double]$kr.Height
        if ($ka -gt $mainArea) { $mainArea = $ka; $main = $ke }
    } catch { }
}
if ($main -eq $null) { Fail 'calc-win' 'no-main-window' }
Emit 'calc-win' 'ok' ('pid=' + $proc.Id)

function ById([string]$id, [int]$ms = 5000) {
    $c = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $id)
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($sw.ElapsedMilliseconds -lt $ms) {
        $e = $main.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $c)
        if ($e -ne $null) { return $e }
        Start-Sleep -Milliseconds 150
    }
    return $null
}

$calc = $null
if ($CalcButtonId -ne '') { $calc = ById $CalcButtonId 5000 }
if ($calc -eq $null) { $calc = ById 'CalculationButtonStart' 5000 }
if ($calc -eq $null) { Fail 'calc-start' 'calculation-button-missing-use-CalcButtonId' }

$enabled = $true
$label = ''
try { $enabled = $calc.Current.IsEnabled } catch { }
try { $label = $calc.Current.Name } catch { }
Emit 'calc-start' 'ok' ('enabled=' + $enabled + ' label=' + $label)

# Three states, not two. Measured 2026-11-30 on the 208 project: right after
# opening the .evo the start button is DISABLED while DiscardResultsButton is
# ENABLED -- that means "results are already current", not "you cannot
# calculate". evo enables the start button only when the project is dirty.
# Treating that as a failure would make an untouched project look broken.
if (-not $enabled) {
    $discard = ById 'DiscardResultsButton' 2500
    $hasResults = $false
    if ($discard -ne $null) { try { $hasResults = $discard.Current.IsEnabled } catch { } }
    if ($hasResults) {
        Emit 'calc-skip' 'ok' 'results-already-current'
        Emit 'calc-done' 'ok'
        exit 0
    }
    Fail 'calc-start' 'calc-button-disabled scene-may-lack-calculation-point'
}

# Signature of every "N lx" text in the window. Compare before/after instead of
# assuming evo clears the panel: measured 2026-11-30 (208 project, 1 light
# added) evo kept showing the OLD numbers for the whole recalculation, so the
# ugr.ps1 rule "must see a dash first" never fired and the wait burned 15 min.
function LxSignature() {
    $all = $main.FindAll([System.Windows.Automation.TreeScope]::Descendants,
                         [System.Windows.Automation.Condition]::TrueCondition)
    $parts = New-Object System.Collections.Generic.List[string]
    for ($i = 0; $i -lt $all.Count; $i++) {
        $nm = ''
        try { $nm = $all.Item($i).Current.Name } catch { continue }
        if ($nm -match '\d+(?:[.,]\d+)?\s*lx') { $parts.Add($nm) }
    }
    return ($parts -join '|')
}

$sigBefore = LxSignature
try {
    $calc.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
} catch {
    Fail 'calc-start' 'calculation-invoke-failed'
}

$sw = [Diagnostics.Stopwatch]::StartNew()
$busySeen = $false
$done = $false
$via = ''
$lastSig = ''
$stable = 0
while ($sw.ElapsedMilliseconds -lt $CalcTimeoutMs) {
    # (A) label edge -- only meaningful when the element exists AND flips.
    $cur = ById 'CalculationCommandText' 800
    if ($cur -ne $null) {
        $name = ''
        try { $name = $cur.Current.Name } catch { }
        if ($name -ne $label) { $busySeen = $true }
        elseif ($busySeen) { $done = $true; $via = 'label'; break }
    }
    # (B) values changed AND stayed changed for two polls. The 8 s floor keeps a
    # repaint from firing on a half-written panel.
    if ($sw.Elapsed.TotalSeconds -ge 8) {
        $sig = LxSignature
        if ($sig -ne '' -and $sig -ne $sigBefore) {
            if ($sig -eq $lastSig) { $stable++ } else { $stable = 0; $lastSig = $sig }
            if ($stable -ge 2) { $done = $true; $via = 'changed'; break }
        }

    }
    Start-Sleep -Milliseconds 900
}
if (-not $done) {
    Fail 'calc-wait' ('calculation-timeout sec=' + [int]$sw.Elapsed.TotalSeconds)
}
Emit 'calc-wait' 'ok' ('via=' + $via + ' sec=' + [int]$sw.Elapsed.TotalSeconds)
if ($SaveAfter) {
    $saveBtn = ById 'Save' 2000
    if ($saveBtn -ne $null) {
        $saveEnabled = $false
        try { $saveEnabled = [bool]$saveBtn.Current.IsEnabled } catch { }
        if ($saveEnabled) {
            try {
                $saveBtn.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
                Start-Sleep -Milliseconds 1200
                $saveSw = [Diagnostics.Stopwatch]::StartNew()
                $saveAsDismissed = $false
                $dialogCond = New-Object System.Windows.Automation.PropertyCondition(
                    [System.Windows.Automation.AutomationElement]::ClassNameProperty, '#32770')
                $rootEl = [System.Windows.Automation.AutomationElement]::RootElement
                while ($saveSw.Elapsed.TotalSeconds -lt 8) {
                    $dlgs = $null
                    try {
                        $dlgs = $rootEl.FindAll([System.Windows.Automation.TreeScope]::Children, $dialogCond)
                    } catch { }
                    if ($dlgs -ne $null -and $dlgs.Count -gt 0) {
                        $hitDlg = $false
                        foreach ($d in $dlgs) {
                            $dPid = 0
                            try { $dPid = $d.Current.ProcessId } catch { }
                            if ($dPid -eq $proc.Id) {
                                $hitDlg = $true
                                try {
                                    Add-Type -AssemblyName System.Windows.Forms -ErrorAction SilentlyContinue
                                    [System.Windows.Forms.SendKeys]::SendWait('{ESC}')
                                } catch { }
                                break
                            }
                        }
                        if ($hitDlg) {
                            $saveAsDismissed = $true
                            Start-Sleep -Milliseconds 400
                            break
                        }
                    }
                    $curName = ''
                    $curResp = $true
                    try { $curName = $win.Current.Name } catch { $curResp = $false }
                    if ($curResp -and $saveSw.Elapsed.TotalSeconds -ge 1.0) {
                        $settled = $true
                        try { $settled = (-not [bool]$saveBtn.Current.IsEnabled) -or (-not $curName.EndsWith('*')) } catch { }
                        if ($settled) { break }
                    }
                    Start-Sleep -Milliseconds 400
                }
                if ($saveAsDismissed) {
                    Emit 'calc-save' 'warn' 'skip=save-as-dialog-dismissed'
                } else {
                    Emit 'calc-save' 'ok'
                }
            } catch {
                Emit 'calc-save' 'warn' 'skip=save-invoke-failed'
            }
        } else {
            Emit 'calc-save' 'ok' 'skip=save-unavailable'
        }
    } else {
        Emit 'calc-save' 'ok' 'skip=save-unavailable'
    }
}
Emit 'calc-done' 'ok'
exit 0
