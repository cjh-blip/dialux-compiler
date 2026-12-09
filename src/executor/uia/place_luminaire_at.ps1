# ASCII ONLY. Place luminaires at explicit coordinates through DIALux UIA.
#
# Proven recipe (2026-11-25, DIALux evo 14.1):
#   construction mode -> luminaire tool -> open "used in project" catalog ->
#   select item -> CLOSE catalog -> aid_DrawPoint -> click canvas ->
#   answer "results invalid" -> write PositionVectorControl_X/Y/Z +
#   RotationVectorControl_Z -> Save.
#
# Input: -PlanPath points to a JSON file:
#   {"placements":[{"x":1.0,"y":2.0,"z":4.0,"rot_z":0.0,"prototype":"NPTLED351"}, ...]}
# "prototype" is matched case-insensitively as a substring of the catalog item
# name. Placements must be grouped by prototype (the script re-selects whenever
# the prototype changes); Python side sorts them.
param(
    [Parameter(Mandatory = $true)][string]$PlanPath,
    [string]$ProcessName = 'DIALux_x64',
    [int]$TargetPid = 0,
    [int]$TimeoutMs = 8000,
    [switch]$Save,
    [string]$StatePath = ''
)

$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

# ---------------- where-are-we marks ----------------
# One line, overwritten in place: "<label> <ms since start>".
# Written BEFORE each risky UIA call, so if the call never returns the file
# still holds the label of the step that hung. Nothing goes to stdout: the
# STEP stream is a contract, and a heartbeat every 200 ms would drown it.
# Python reads this file only after a timeout, then deletes it.
$script:MarkPath = $StatePath
$script:MarkT0 = [System.Diagnostics.Stopwatch]::StartNew()
function Mark([string]$label) {
    if ([string]::IsNullOrEmpty($script:MarkPath)) { return }
    try {
        $line = $label + ' ' + $script:MarkT0.ElapsedMilliseconds
        [System.IO.File]::WriteAllText(
            $script:MarkPath, $line, [System.Text.Encoding]::ASCII)
    } catch { }
}
Mark 'boot'

if (-not ([System.Management.Automation.PSTypeName]'PL.U').Type) {
Add-Type @"
using System;
using System.Runtime.InteropServices;
namespace PL {
  public class U {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint f, uint dx, uint dy, uint d, UIntPtr e);
    [DllImport("user32.dll")] public static extern bool AttachThreadInput(int a, int b, bool f);
    [DllImport("kernel32.dll")] public static extern int GetCurrentThreadId();
    [DllImport("user32.dll")] public static extern int GetWindowThreadProcessId(IntPtr h, ref int pid);
  }
}
"@
}

function Emit([string]$name, [string]$status, [string]$detail = '') {
    # Write straight to stdout instead of the pipeline. A function that emits
    # progress AND returns a value would otherwise hand its caller an array of
    # strings plus that value -- and a non-empty array is always truthy, so a
    # "return $false" became "success". Measured 2026-11-26: asking for a
    # prototype that does not exist still placed a luminaire, silently reusing
    # whatever the catalog had selected (it landed as "Opple LEDPanelRc-...").
    [Console]::Out.WriteLine(("STEP {0} {1} {2}" -f $name, $status, $detail))
    [Console]::Out.Flush()
}
function Fail([string]$name, [string]$detail) {
    Emit $name 'fail' $detail
    exit 1
}

if ($TargetPid -gt 0) {
    $proc = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
} else {
    $proc = Get-Process -Name $ProcessName -ErrorAction SilentlyContinue |
            Where-Object { $_.MainWindowHandle -ne 0 } |
            Sort-Object StartTime -Descending | Select-Object -First 1
}
if ($proc -eq $null) { Fail 'init' 'no-window-process' }
$root = [System.Windows.Automation.AutomationElement]::RootElement
$pc = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $proc.Id)

# Never trust MainWindowHandle. When evo is started by WMI the OS hands the
# "main window" title to a 76x35 helper window, so neither its handle nor its
# descendants contain the toolbar -- every later ById call then fails with
# btn-missing. Take every top-level window owned by the pid and keep the largest.
$cands = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $pc)
$main = $null
$bestArea = -1
foreach ($c in $cands) {
    try {
        $r = $c.Current.BoundingRectangle
        $a = [double]$r.Width * [double]$r.Height
        if ($a -gt $bestArea) { $bestArea = $a; $main = $c }
    } catch { }
}
if ($main -eq $null) { Fail 'init' 'main-window-not-found' }

$hMain = [IntPtr]::Zero
try { $hMain = [IntPtr]$main.Current.NativeWindowHandle } catch { }
if ($hMain -eq [IntPtr]::Zero) { $hMain = [IntPtr]$proc.MainWindowHandle }
$hFg = [PL.U]::GetForegroundWindow()
$tidFg = 0
if ($hFg -ne [IntPtr]::Zero) { [void][PL.U]::GetWindowThreadProcessId($hFg, [ref]$tidFg) }
$tidMe = [PL.U]::GetCurrentThreadId()
$attached = $false
if ($tidFg -ne 0 -and $tidFg -ne $tidMe) { $attached = [PL.U]::AttachThreadInput($tidMe, $tidFg, $true) }
[void][PL.U]::SetForegroundWindow($hMain)
if ($attached) { [void][PL.U]::AttachThreadInput($tidMe, $tidFg, $false) }
Start-Sleep -Milliseconds 500

function ById([string]$id, [int]$ms = 0) {
    if ($ms -le 0) { $ms = $TimeoutMs }
    $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $id)
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($sw.ElapsedMilliseconds -lt $ms) {
        $el = $main.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
        if ($el -ne $null) { return $el }
        Start-Sleep -Milliseconds 100
    }
    return $null
}
function SetValText($el, [string]$v) {
    if ($el -eq $null) { return $false }
    try {
        $el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue($v)
        return $true
    } catch { return $false }
}
function ReadVal($el) {
    if ($el -eq $null) { return '' }
    try { return $el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value }
    catch { return '' }
}
function AnswerDialogs() {
    $hits = 0
    for ($k = 0; $k -lt 3; $k++) {
        $info = ById 'InformationBox' 600
        if ($info -eq $null) { break }
        $yes = ById 'Yes' 800
        if ($yes -ne $null) {
            try { $yes.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke(); $hits++ } catch { }
        }
        Start-Sleep -Milliseconds 900
    }
    return $hits
}

# ---------------- read the plan ----------------
if (-not (Test-Path -LiteralPath $PlanPath)) { Fail 'plan' 'plan-file-missing' }
$planText = Get-Content -LiteralPath $PlanPath -Raw -Encoding UTF8
try { $plan = $planText | ConvertFrom-Json } catch { Fail 'plan' 'plan-json-invalid' }
$placements = @($plan.placements)
if ($placements.Count -eq 0) { Fail 'plan' 'no-placements' }
Emit 'plan' 'ok' ("count=" + $placements.Count)

# ---------------- enter the luminaire tool ----------------
Mark 'nav.construction'
$cm = ById 'MenuGotoConstructionMode' 4000
if ($cm -eq $null) { Fail 'nav' 'construction-menu-missing' }
try { $cm.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Collapse() } catch { }
$cm.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Expand()
Start-Sleep -Milliseconds 700
Mark 'nav.luminaire-tool'
$lumTool = ById 'MenuGotoShowLuminaireArrangementTool' 3000
if ($lumTool -eq $null) { Fail 'nav' 'luminaire-menu-item-missing' }
$lumTool.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
Start-Sleep -Milliseconds 1800
Mark 'nav.tool-active'
if ((ById 'aid_DrawPoint' 4000) -eq $null) { Fail 'nav' 'luminaire-tool-not-active' }
Emit 'nav' 'ok'

$render = ById '_renderHost' 4000
if ($render -eq $null) { Fail 'canvas' 'render-host-missing' }
$rect = $render.Current.BoundingRectangle

# ---------------- catalog helpers ----------------
function OpenCatalog() {
    $btn = ById 'LuminaireCatalogButton' 3000
    if ($btn -eq $null) { return $null }
    $tp = $btn.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern)
    if ($tp.Current.ToggleState -ne [System.Windows.Automation.ToggleState]::On) {
        $tp.Toggle(); Start-Sleep -Milliseconds 1200
    }
    return $btn
}
function CloseCatalog($btn) {
    if ($btn -eq $null) { return }
    try {
        $tp = $btn.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern)
        if ($tp.Current.ToggleState -eq [System.Windows.Automation.ToggleState]::On) {
            $tp.Toggle(); Start-Sleep -Milliseconds 1000
        }
    } catch { }
}
function SelectPrototype([string]$want) {
    $btn = OpenCatalog
    if ($btn -eq $null) { Emit 'catalog' 'fail' 'button-missing'; return $false }
    $lst = ById 'CatalogListBox' 3500
    if ($lst -eq $null) { CloseCatalog $btn; Emit 'catalog' 'fail' 'list-missing'; return $false }
    $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::ListItem)
    $items = $lst.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
    $found = $null
    $names = @()
    foreach ($it in $items) { $names += $it.Current.Name }
    # $want may carry several candidates separated by '|', most specific first.
    # The catalog name does not always equal the IES file name: one and the same
    # product shows up as "NPTLED351_NVC.IES" in one project and as
    # "LEDPanelRc-S-Re295-30W-4000-WH-U19 (140063718)" in another, i.e. the
    # manufacturer prefix and the extension get dropped by evo. Trying a single
    # guess therefore fails on perfectly valid input, so callers pass a list.
    # Each candidate is additionally expanded with the prefix-stripped form, the
    # same rule luminaire.ps1 already uses for the arrange path -- one product
    # must not resolve differently depending on which action places it.
    $cands = @()
    foreach ($raw in ([string]$want).Split('|')) {
        $c = $raw.Trim()
        if ($c.Length -eq 0) { continue }
        if ($cands -notcontains $c) { $cands += $c }
        if ($c -match '^[^_]+_(.+)$') {
            $stripped = $Matches[1]
            if ($cands -notcontains $stripped) { $cands += $stripped }
        }
    }
    $matchedBy = ''
    foreach ($c in $cands) {
        foreach ($it in $items) {
            if ($it.Current.Name -like ("*" + $c + "*")) { $found = $it; $matchedBy = $c; break }
        }
        if ($found -ne $null) { break }
    }
    if ($found -eq $null -and $cands.Count -eq 0) {
        # 2026-12-09 real-machine evidence: placements without a prototype let
        # the old (first) fallback place whatever the catalog had selected --
        # DIALux placeholder lamps ("please replace", 20 lm) landed in a 48 m2 room
        # (1.87 lx) while the receipt still said placed=12. An empty prototype
        # is a CALLER contract violation, not a guess candidate: fail loudly
        # with the catalog names so the next caller can fix its payload.
        CloseCatalog $btn
        Emit 'catalog' 'fail' ('prototype-missing have=' + ($names -join ' | '))
        return $false
    }
    if ($found -eq $null) {
        CloseCatalog $btn
        Emit 'catalog' 'fail' ('prototype-not-found:' + $want + ' have=' + ($names -join ' | '))
        return $false
    }
    try {
        Mark 'proto.select'
        $found.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
        Start-Sleep -Milliseconds 1100
    } catch { }
    $okSel = $false
    try { $okSel = $found.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Current.IsSelected } catch { }
    CloseCatalog $btn
    Emit 'catalog' 'ok' ('want=' + $want + ' via=' + $matchedBy + ' got=' + $found.Current.Name + ' isSelected=' + $okSel)
    return $okSel
}

# ---------------- place ----------------
$currentProto = $null
$placedCount = 0

for ($i = 0; $i -lt $placements.Count; $i++) {
    $p = $placements[$i]
    $tag = 'p' + ($i + 1)
    $want = [string]$p.prototype
    if ($i -eq 0 -or $want -ne $currentProto) {
        $sel = SelectPrototype $want
        if (-not $sel) {
            Emit $tag 'fail' ('prototype-select-failed:' + $want)
            continue
        }
        $currentProto = $want
    }

    Mark ($tag + '.drawpoint')
    $dp = ById 'aid_DrawPoint' 3000
    if ($dp -eq $null) { Emit $tag 'fail' 'drawpoint-missing'; continue }
    try { $dp.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke() } catch { }
    Start-Sleep -Milliseconds 600

    # deterministic click spot inside the canvas, cycling to avoid stacking
    $f = (($i % 9) / 10.0)
    $px = [int]($rect.X + ($rect.Width * (0.25 + $f * 0.30)))
    $py = [int]($rect.Y + ($rect.Height * (0.35 + $f * 0.20)))
    Mark ($tag + '.click')
    [void][PL.U]::SetCursorPos($px, $py)
    Start-Sleep -Milliseconds 130
    [PL.U]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
    [PL.U]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 1400
    Mark ($tag + '.dialogs')
    [void](AnswerDialogs)

    Mark ($tag + '.pos-read')
    $xEl = ById 'PositionVectorControl_X' 2500
    if ($xEl -eq $null) { Emit $tag 'fail' 'position-controls-missing'; continue }
    $yEl = ById 'PositionVectorControl_Y' 1500
    $zEl = ById 'PositionVectorControl_Z' 1500

    Mark ($tag + '.pos-write')
    $okX = SetValText $xEl ([string]$p.x)
    $okY = SetValText $yEl ([string]$p.y)
    $okZ = SetValText $zEl ([string]$p.z)
    Start-Sleep -Milliseconds 350

    $rotZ = 0.0
    if ($p.PSObject.Properties.Name -contains 'rot_z') { $rotZ = [double]$p.rot_z }
    if ($rotZ -ne 0.0) {
        $rEl = ById 'RotationVectorControl_Z' 1500
        if ($rEl -ne $null) { [void](SetValText $rEl ([string]$rotZ)) }
    }

    Mark ($tag + '.readback')
    $nameEl = ById 'ArrangementObjectName' 1200
    $gotName = ReadVal $nameEl
    $rx = ReadVal $xEl; $ry = ReadVal $yEl; $rz = ReadVal $zEl

    if ($okX -and $okY -and $okZ) {
        $placedCount = $placedCount + 1
        Emit $tag 'ok' ("want=" + $p.x + "," + $p.y + "," + $p.z +
                        " got=" + $rx + "," + $ry + "," + $rz + " name=" + $gotName)
    } else {
        Emit $tag 'fail' ("set-failed w=" + $okX + $okY + $okZ +
                          " want=" + $p.x + "," + $p.y + "," + $p.z +
                          " got=" + $rx + "," + $ry + "," + $rz)
    }
}

# ---------------- save ----------------
if ($Save) {
    Start-Sleep -Milliseconds 900
    # NOTE: do NOT name this $save. PowerShell variable names are case-insensitive,
    # so $save would collide with the [switch]$Save parameter above and assigning an
    # AutomationElement to a SwitchParameter throws at invoke time (found on the
    # first real run, 2026-11-25).
    $saveBtn = ById 'Save' 3500
    if ($saveBtn -eq $null) { Fail 'save' 'save-button-missing' }
    try {
        Mark 'save.button'
        $saveBtn.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
        Start-Sleep -Milliseconds 3200
        Mark 'save.dialogs'
        [void](AnswerDialogs)
        Mark 'save.done'
        Emit 'save' 'ok' ''
    } catch {
        Emit 'save' 'fail' ('invoke-error:' + $_.Exception.Message)
    }
} else {
    Emit 'save' 'ok' 'skipped(no -Save switch)'
}

# Report how many units really made it, not how many were requested: the two
# differ exactly when something failed, which is when the number matters.
Emit 'place-done' 'ok' ("placed=" + $placedCount + "/" + $placements.Count)
