## report_saveas.ps1 -- export the open DIALux 14.1 report natively via
## Save As -> PDF (vector text, fast, compact), with optional full-document
## rendering before opening the Save As menu.
##
## Steps emitted (parsed by src/executor/uia/report.py):
##   STEP report-mode        ok|fail <detail>
##   STEP report-render      ok|fail <detail>
##   STEP report-saveas-menu ok|fail <detail>
##   STEP report-pdf-options ok|fail <detail>
##   STEP report-save        ok|fail <detail>
##   STEP report-wait        ok|fail <detail>
##   STEP report-done        ok
##
## ASCII ONLY (PS 5.1 reads UTF-8 .ps1 as GBK; non-ASCII breaks parsing).
param(
    [Parameter(Mandatory = $true)][string]$PdfPath,
    [string]$ProcessName = 'DIALux_x64',
    [int]$TargetPid = 0,
    [int]$WaitTimeoutMs = 60000,
    [int]$DialogTimeoutMs = 20000,
    [int]$RenderFull = 1,
    [int]$RenderTimeoutMs = 30000,
    [string]$SaveAsMenuId = '',
    [string]$BreadCrumbPath = ''
)
$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName WindowsBase

try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

if (-not ([System.Management.Automation.PSTypeName]'RPSA.U').Type) {
$csSource = @"
using System;
using System.Text;
using System.Runtime.InteropServices;
namespace RPSA {
  public class U {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint f, uint dx, uint dy, uint d, UIntPtr e);
    [DllImport("user32.dll")] public static extern bool AttachThreadInput(int a, int b, bool f);
    [DllImport("kernel32.dll")] public static extern int GetCurrentThreadId();
    [DllImport("user32.dll")] public static extern int GetWindowThreadProcessId(IntPtr h, ref int pid);
    [DllImport("user32.dll", CharSet=CharSet.Auto)] public static extern IntPtr FindWindowEx(IntPtr p, IntPtr c, string cls, string win);
    [DllImport("user32.dll")] public static extern IntPtr GetDlgItem(IntPtr h, int id);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll", CharSet=CharSet.Auto)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int max);
    [DllImport("user32.dll", CharSet=CharSet.Auto)] public static extern bool SetWindowText(IntPtr h, string t);
    [DllImport("user32.dll")] public static extern IntPtr SendMessage(IntPtr h, int m, IntPtr w, IntPtr l);
    [DllImport("user32.dll", CharSet=CharSet.Auto)]
    public static extern IntPtr SendMessageTimeout(IntPtr h, int m, UIntPtr w, IntPtr l, uint flags, uint timeout, out UIntPtr result);
    [DllImport("user32.dll", CharSet=CharSet.Auto, EntryPoint="SendMessageTimeout")]
    public static extern IntPtr SendMessageTimeoutStr(IntPtr h, int m, IntPtr w, string l, uint flags, uint timeout, out IntPtr result);
    [DllImport("user32.dll", CharSet=CharSet.Auto, EntryPoint="SendMessageTimeout")]
    public static extern IntPtr SendMessageTimeoutBuf(IntPtr h, int m, IntPtr w, StringBuilder l, uint flags, uint timeout, out IntPtr result);
    [DllImport("user32.dll", CharSet=CharSet.Auto, EntryPoint="SendMessageTimeout")]
    public static extern IntPtr SendMessageTimeoutPtr(IntPtr h, int m, IntPtr w, IntPtr l, uint flags, uint timeout, out IntPtr result);

    public static IntPtr SafeSend(IntPtr h, int m, IntPtr w, IntPtr l) {
      UIntPtr res;
      IntPtr ok = SendMessageTimeout(h, m, (UIntPtr)(long)w, l, 0x0002, 3000, out res);
      if (ok == IntPtr.Zero) return IntPtr.Zero;
      return (IntPtr)((long)res);
    }

    public static string LastStage = "saveas-start";
    private static IntPtr wTarget = IntPtr.Zero;
    private static string wCrumb = "";
    private static long NowMs() {
      return (long)(DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalMilliseconds;
    }
    private static void Crumb(string line) {
      if (wCrumb == null || wCrumb.Length == 0) return;
      try { System.IO.File.AppendAllText(wCrumb, line + "\n"); } catch { }
    }
    public static void WSetCrumb(string path) { wCrumb = path == null ? "" : path; }
    public static void WMark(string stage) {
      LastStage = stage;
      Crumb("STAGE " + NowMs() + " stage=" + stage);
    }
    public static void WTarget(IntPtr h) {
      wTarget = h;
      Crumb("TARGET " + NowMs() + " target=0x" + h.ToInt64().ToString("x"));
    }
  }
}
"@
$addErr = $null
try { Add-Type -TypeDefinition $csSource -ErrorAction Stop } catch { $addErr = $_ }
if ($addErr -ne $null) {
    $raw = ("$($addErr.Exception.Message) | " + ($addErr.InvocationInfo.PositionMessage -replace '\s+', ' '))
    $lnM = [regex]::Match($raw, '\.cs\((\d+)\)')
    $lnS = 'unknown'
    if ($lnM.Success) { $lnS = $lnM.Groups[1].Value }
    $raw = ($raw -replace "'", '')
    if ($raw.Length -gt 300) { $raw = $raw.Substring(0, 300) }
    Write-Output ("STEP report-init fail add-type-compile-failed line={0} errors='{1}'" -f $lnS, $raw)
    exit 1
}
}

function Emit([string]$name, [string]$status, [string]$detail = '') {
    Write-Output ("STEP {0} {1} {2}" -f $name, $status, $detail)
}
function Fail([string]$name, [string]$detail) {
    Emit $name 'fail' $detail
    exit 1
}
function Esc([string]$s) {
    $sb = New-Object System.Text.StringBuilder
    foreach ($ch in $s.ToCharArray()) {
        $c = [int][char]$ch
        if ($c -lt 32) { [void]$sb.Append(' ') }
        elseif ($c -lt 127) { [void]$sb.Append($ch) }
        else { [void]$sb.Append(('\u{0:X4}' -f $c)) }
    }
    return $sb.ToString()
}
function ById([string]$id, [int]$ms = 3000, [System.Windows.Automation.AutomationElement]$scope = $null) {
    if ($scope -eq $null) { $scope = $main }
    $c = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $id)
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($sw.ElapsedMilliseconds -lt $ms) {
        try {
            $e = $scope.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $c)
            if ($e -ne $null) { return $e }
        } catch { }
        Start-Sleep -Milliseconds 120
    }
    return $null
}
function ClickCenter([object]$el) {
    $rect = $el.Current.BoundingRectangle
    $x = [int]($rect.X + ($rect.Width / 2.0))
    $y = [int]($rect.Y + ($rect.Height / 2.0))
    [void][RPSA.U]::SetCursorPos($x, $y)
    Start-Sleep -Milliseconds 120
    [RPSA.U]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
    [RPSA.U]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
}
function Invoke-OrClick([object]$el) {
    try {
        $el.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
        return 'invoke'
    } catch { }
    try {
        $el.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
        return 'select'
    } catch { }
    ClickCenter $el
    return 'click'
}
function Get-PageTotal([System.Windows.Automation.AutomationElement]$scope) {
    $el = ById 'buttonPageGoTo' 400 $scope
    if ($el -eq $null) { return 0 }
    $nm = ''
    try { $nm = [string]$el.Current.Name } catch { }
    $m = [regex]::Match($nm, '/\s*(\d+)')
    if ($m.Success) { return [int]$m.Groups[1].Value }
    return 0
}
function Wait-Dialog([int]$ms, [IntPtr]$skipHwnd, [string]$step = 'report-save') {
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($sw.ElapsedMilliseconds -lt $ms) {
        [RPSA.U]::WMark('wait-save-dialog')
        $h = [RPSA.U]::FindWindowEx([IntPtr]::Zero, [IntPtr]::Zero, '#32770', [NullString]::Value)
        $spin = 0
        while ($h -ne [IntPtr]::Zero) {
            $spin++
            if ($spin -gt 2000) {
                $errTxt = 'none'
                if ($Error.Count -gt 0) { $errTxt = "$($Error[0])" }
                $errTxt = ($errTxt -replace '\s+', ' ')
                if ($errTxt.Length -gt 160) { $errTxt = $errTxt.Substring(0, 160) }
                Fail $step ('wait-dialog-spin-timeout spin=' + $spin + " last='" + $errTxt + "'")
            }
            if ($h -ne $skipHwnd -and [RPSA.U]::IsWindowVisible($h)) {
                $dpid = 0
                [void][RPSA.U]::GetWindowThreadProcessId($h, [ref]$dpid)
                if ($dpid -eq $proc.Id) { return $h }
            }
            $h = [RPSA.U]::FindWindowEx([IntPtr]::Zero, $h, '#32770', [NullString]::Value)
        }
        Start-Sleep -Milliseconds 250
    }
    return [IntPtr]::Zero
}

$crumb = $BreadCrumbPath
if ($crumb -eq '') { $crumb = (Join-Path $env:TEMP 'dialux_report_saveas_crumb.txt') }
[RPSA.U]::WSetCrumb($crumb)
[RPSA.U]::WTarget([IntPtr]::Zero)
[RPSA.U]::WMark('saveas-init')

# ------------------------------------------------------------------ context
$proc = $null
if ($TargetPid -gt 0) {
    $proc = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
    if ($proc -eq $null) { $TargetPid = 0 }
}
if ($TargetPid -eq 0) {
    $proc = Get-Process -Name $ProcessName -ErrorAction SilentlyContinue |
            Where-Object { $_.MainWindowHandle -ne 0 } |
            Sort-Object StartTime -Descending | Select-Object -First 1
    if ($proc -eq $null) {
        $proc = Get-Process -Name $ProcessName -ErrorAction SilentlyContinue |
                Sort-Object StartTime -Descending | Select-Object -First 1
    }
}
if ($proc -eq $null) { Fail 'report-mode' 'no-window-process' }

$root = [System.Windows.Automation.AutomationElement]::RootElement
$pc = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $proc.Id)
$tops = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $pc)
$main = $null
$mainArea = 0.0
for ($topIdx = 0; $topIdx -lt $tops.Count; $topIdx++) {
    $topEl = $tops.Item($topIdx)
    $topRect = $null
    try { $topRect = $topEl.Current.BoundingRectangle } catch { }
    if ($topRect -eq $null) { continue }
    $topArea = [double]$topRect.Width * [double]$topRect.Height
    if ($topArea -gt $mainArea) { $mainArea = $topArea; $main = $topEl }
}
if ($main -eq $null) { Fail 'report-mode' 'main-window-not-found' }

$hMain = [IntPtr]::Zero
try { $hMain = [IntPtr]$main.Current.NativeWindowHandle } catch { }
if ($hMain -eq [IntPtr]::Zero) { $hMain = [IntPtr]$proc.MainWindowHandle }
[RPSA.U]::WTarget($hMain)

$hFg = [RPSA.U]::GetForegroundWindow()
$tidFg = 0
if ($hFg -ne [IntPtr]::Zero) { [void][RPSA.U]::GetWindowThreadProcessId($hFg, [ref]$tidFg) }
$tidMe = [RPSA.U]::GetCurrentThreadId()
$attached = $false
if ($tidFg -ne 0 -and $tidFg -ne $tidMe) {
    $attached = [RPSA.U]::AttachThreadInput($tidMe, $tidFg, $true)
}
[void][RPSA.U]::SetForegroundWindow($hMain)
if ($attached) { [void][RPSA.U]::AttachThreadInput($tidMe, $tidFg, $false) }
Start-Sleep -Milliseconds 300

# ------------------------------------------------------- 1) report mode
[RPSA.U]::WMark('report-mode')
$prAnchor = ById 'ButtonPrintDocument' 600 $main
$modeVia = 'already'
if ($prAnchor -eq $null) {
    $tabCond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::TabItem)
    $allTabs = $main.FindAll([System.Windows.Automation.TreeScope]::Descendants, $tabCond)
    $outTab = $null
    for ($ti = 0; $ti -lt $allTabs.Count; $ti++) {
        $te = $allTabs.Item($ti)
        $tnm = ''
        $trc = $null
        try { $tnm = [string]$te.Current.Name } catch { continue }
        if ($tnm -eq '') { continue }
        try { $trc = $te.Current.BoundingRectangle } catch { }
        if ($trc -eq $null -or $trc.Width -le 0) { continue }
        if ($tnm.IndexOf('OutputMode') -ge 0) { $outTab = $te; break }
    }
    if ($outTab -ne $null) {
        $modeVia = 'output-tab:' + (Invoke-OrClick $outTab)
        Start-Sleep -Milliseconds 600
        $prAnchor = ById 'ButtonPrintDocument' 5000 $main
    } else {
        # Fallback: Report/Export strip labels lack UIA TabItems when inactive;
        # cluster ModeSelectionTabControl rows and FromPoint-scan along the mode row.
        $tabsRoot = ById 'ModeSelectionTabControl' 2500 $main
        $scanTabs = $allTabs
        if ($tabsRoot -ne $null) {
            try { $scanTabs = $tabsRoot.FindAll([System.Windows.Automation.TreeScope]::Descendants, $tabCond) } catch { }
        }
        $items4 = @()
        for ($q = 0; $q -lt $scanTabs.Count; $q++) {
            try {
                $r4 = $scanTabs.Item($q).Current.BoundingRectangle
                if ($r4.Width -le 0) { continue }
                $nmA = ''
                try { $nmA = [string]$scanTabs.Item($q).Current.Name } catch { $nmA = '' }
                $items4 += [pscustomobject]@{
                    X    = [double]$r4.X
                    R    = [double]($r4.X + $r4.Width)
                    Cy   = [double]($r4.Y + ($r4.Height / 2.0))
                    Name = $nmA
                }
            } catch { }
        }
        if ($items4.Count -eq 0) {
            Fail 'report-mode' 'modebar-tabitems-empty'
        }
        $items4 = @($items4 | Sort-Object -Property Cy)
        $rows4 = @()
        $curRow = @()
        $anchorCy = 0.0
        foreach ($itA in $items4) {
            if ($curRow.Count -eq 0) {
                $curRow = @($itA)
                $anchorCy = $itA.Cy
            } elseif ([math]::Abs(($itA.Cy - $anchorCy)) -le 8.0) {
                $curRow += $itA
            } else {
                $rows4 += ,$curRow
                $curRow = @($itA)
                $anchorCy = $itA.Cy
            }
        }
        if ($curRow.Count -gt 0) { $rows4 += ,$curRow }
        $pick4 = $null
        foreach ($rowA in $rows4) {
            $anchorHit = $false
            foreach ($itB in $rowA) {
                if ($itB.Name -match 'ResultMode') { $anchorHit = $true; break }
            }
            if ($anchorHit) { $pick4 = $rowA; break }
        }
        if ($pick4 -eq $null) {
            $candA = @()
            foreach ($rowA in $rows4) {
                if ($rowA.Count -lt 2) { continue }
                $mnB = [double]::MaxValue
                $mxB = 0.0
                $cySum = 0.0
                foreach ($itB in $rowA) {
                    if ($itB.X -lt $mnB) { $mnB = $itB.X }
                    if ($itB.R -gt $mxB) { $mxB = $itB.R }
                    $cySum += $itB.Cy
                }
                $candA += [pscustomobject]@{ Row = $rowA; Cy = ($cySum / $rowA.Count); Span = ($mxB - $mnB) }
            }
            if ($candA.Count -gt 0) {
                $bestA = $candA | Sort-Object -Property @{Expression = 'Cy'; Ascending = $true}, @{Expression = 'Span'; Descending = $true} | Select-Object -First 1
                $pick4 = $bestA.Row
            }
        }
        if ($pick4 -eq $null) {
            Fail 'report-mode' 'modebar-row-empty'
        }
        $minX = [double]::MaxValue
        $maxX = 0.0
        $midY = 0.0
        foreach ($itC in $pick4) {
            if ($itC.X -lt $minX) { $minX = $itC.X }
            if ($itC.R -gt $maxX) { $maxX = $itC.R }
            $midY += $itC.Cy
        }
        $midY = [int]($midY / $pick4.Count)
        $scanX0 = [int]($minX - 8)
        $scanX1 = [int]($maxX + 320)
        $repW = -join ([char[]]@(0x62A5, 0x8868))
        $expW = -join ([char[]]@(0x5BFC, 0x51FA))
        $hitRep = $null
        $hitRepX = 0
        $hitExp = $null
        $hitExpX = 0
        $hits = @()
        for ($sx = $scanX0; $sx -le $scanX1; $sx += 8) {
            $el4 = $null
            try { $el4 = [System.Windows.Automation.AutomationElement]::FromPoint((New-Object System.Windows.Point($sx, $midY))) } catch { }
            if ($el4 -eq $null) { continue }
            $nm4 = ''
            try { $nm4 = [string]$el4.Current.Name } catch { }
            $nm4 = ($nm4 -replace '\s+', ' ').Trim()
            if ($nm4 -eq '') { continue }
            if ($hits.Count -lt 10) {
                $short = if ($nm4.Length -gt 24) { $nm4.Substring(0, 24) } else { $nm4 }
                $hits += ("{0}:{1}" -f $sx, (Esc $short))
            }
            if ($hitRep -eq $null -and $nm4.IndexOf($repW) -ge 0) { $hitRep = $el4; $hitRepX = $sx }
            if ($hitExp -eq $null -and $nm4.IndexOf($expW) -ge 0) { $hitExp = $el4; $hitExpX = $sx }
        }
        $target4 = if ($hitRep -ne $null) { $hitRep } else { $hitExp }
        $targetX = if ($hitRep -ne $null) { $hitRepX } else { $hitExpX }
        if ($target4 -eq $null) {
            Fail 'report-mode' ("modebar-scan-miss hits='{0}'" -f ($hits -join ' ; '))
        }
        $rw4 = 0.0; $rh4 = 0.0
        try { $r4b = $target4.Current.BoundingRectangle; $rw4 = $r4b.Width; $rh4 = $r4b.Height } catch { }
        if ($rw4 -gt 0 -and $rh4 -gt 0) {
            $modeVia = 'modebar-scan:' + (Invoke-OrClick $target4)
        } else {
            [void][RPSA.U]::SetCursorPos($targetX, $midY)
            Start-Sleep -Milliseconds 120
            [RPSA.U]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
            [RPSA.U]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
            $modeVia = 'modebar-scan:pixel'
        }
        Start-Sleep -Milliseconds 800
        $prAnchor = ById 'ButtonPrintDocument' 5000 $main
    }
    if ($prAnchor -eq $null) {
        Fail 'report-mode' ("report-toolbar-not-visible via={0}" -f $modeVia)
    }
}
Emit 'report-mode' 'ok' ("via=saveas mode={0}" -f $modeVia)

# ------------------------------------------------------- 2) render full report
if ($RenderFull -ne 0) {
    [RPSA.U]::WMark('report-render')
    $pagesBefore = Get-PageTotal $main
    $renderBtn = ById 'aid_RenderProjectDocument' 2000 $main
    $renderAct = 'absent'
    if ($renderBtn -ne $null) {
        $isEn = $true
        try { $isEn = [bool]$renderBtn.Current.IsEnabled } catch { }
        if ($isEn) {
            $renderAct = Invoke-OrClick $renderBtn
        } else {
            $renderAct = 'disabled'
        }
    }
    $swR = [Diagnostics.Stopwatch]::StartNew()
    $lastPages = $pagesBefore
    $stablePages = 0
    while ($swR.ElapsedMilliseconds -lt $RenderTimeoutMs) {
        [RPSA.U]::WMark('render-wait')
        Start-Sleep -Milliseconds 500
        $curPages = Get-PageTotal $main
        if ($curPages -ge 2) {
            if ($curPages -eq $lastPages) { $stablePages++ } else { $stablePages = 1 }
            $lastPages = $curPages
            if ($stablePages -ge 2) { break }
        } else {
            $lastPages = $curPages
        }
        if ($renderAct -eq 'absent' -or $renderAct -eq 'disabled') {
            if ($swR.ElapsedMilliseconds -ge 1500) { break }
        }
    }
    $pagesAfter = Get-PageTotal $main
    Emit 'report-render' 'ok' ("act={0} before={1} after={2}" -f $renderAct, $pagesBefore, $pagesAfter)
}

# ------------------------------------------------------- 3) save-as menu -> PDF
[RPSA.U]::WMark('saveas-menu-find')
$saveAsEl = $null
$menuVia = ''
if ($SaveAsMenuId -ne '') {
    $saveAsEl = ById $SaveAsMenuId 2500 $main
    if ($saveAsEl -ne $null) { $menuVia = 'pinned-id' }
}
if ($saveAsEl -eq $null) {
    $prAnchor = ById 'ButtonPrintDocument' 1500 $main
    if ($prAnchor -eq $null) { Fail 'report-saveas-menu' 'print-anchor-missing' }
    $prRect = $prAnchor.Current.BoundingRectangle
    $miCond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::MenuItem)
    $mis = $main.FindAll([System.Windows.Automation.TreeScope]::Descendants, $miCond)
    $bestGap = [double]::MaxValue
    for ($i = 0; $i -lt $mis.Count; $i++) {
        $cand = $mis.Item($i)
        $b = $null
        try { $b = $cand.Current.BoundingRectangle } catch { continue }
        if ($b -eq $null -or $b.Width -le 0 -or $b.Height -le 0) { continue }
        if ([math]::Abs($b.Y - $prRect.Y) -gt 12) { continue }
        $rightEdge = $b.X + $b.Width
        if ($rightEdge -gt ($prRect.X + 8)) { continue }
        $gap = $prRect.X - $rightEdge
        if ($gap -ge -8 -and $gap -lt $bestGap) {
            $bestGap = $gap
            $saveAsEl = $cand
            $menuVia = 'left-of-print'
        }
    }
}
if ($saveAsEl -eq $null) {
    Fail 'report-saveas-menu' 'saveas-menuitem-not-found'
}

$expandVia = 'expand'
try {
    $saveAsEl.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Expand()
} catch {
    $expandVia = Invoke-OrClick $saveAsEl
}
Start-Sleep -Milliseconds 500

[RPSA.U]::WMark('saveas-pdf-item')
$pdfCond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::AutomationIdProperty,
    'ExportFormatMenuItem_Pdf')
$pdfItem = $null
$swM = [Diagnostics.Stopwatch]::StartNew()
while ($swM.ElapsedMilliseconds -lt 3000 -and $pdfItem -eq $null) {
    try { $pdfItem = $main.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $pdfCond) } catch { }
    if ($pdfItem -eq $null) {
        $topsNow = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $pc)
        for ($ti = 0; $ti -lt $topsNow.Count -and $pdfItem -eq $null; $ti++) {
            try { $pdfItem = $topsNow.Item($ti).FindFirst([System.Windows.Automation.TreeScope]::Descendants, $pdfCond) } catch { }
        }
    }
    if ($pdfItem -eq $null) { Start-Sleep -Milliseconds 150 }
}
if ($pdfItem -eq $null) {
    Fail 'report-saveas-menu' ("pdf-menuitem-not-found via={0}/{1}" -f $menuVia, $expandVia)
}
$pdfVia = Invoke-OrClick $pdfItem
Emit 'report-saveas-menu' 'ok' ("via={0}/{1}/{2}" -f $menuVia, $expandVia, $pdfVia)

# ------------------------------------------------------- 4) PDF options panel
[RPSA.U]::WMark('pdf-options-wait')
$optsScope = $null
$okBtn = $null
$swO = [Diagnostics.Stopwatch]::StartNew()
while ($swO.ElapsedMilliseconds -lt $DialogTimeoutMs -and $okBtn -eq $null) {
    [RPSA.U]::WMark('pdf-options-wait')
    $topsO = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $pc)
    for ($ti = 0; $ti -lt $topsO.Count; $ti++) {
        $w = $topsO.Item($ti)
        $bOk = ById 'buttonOk' 150 $w
        if ($bOk -eq $null) { continue }
        $cComp = ById 'comboBoxImageCompressionMethod' 100 $w
        $cOpen = ById 'checkBoxOpenAfterExport' 100 $w
        if ($cComp -ne $null -or $cOpen -ne $null) {
            $optsScope = $w
            $okBtn = $bOk
            break
        }
    }
    if ($okBtn -eq $null) { Start-Sleep -Milliseconds 250 }
}
if ($okBtn -eq $null) {
    Fail 'report-pdf-options' 'pdf-options-panel-not-found'
}

$hOptsSkip = [IntPtr]::Zero
try {
    $hwO = [IntPtr]$optsScope.Current.NativeWindowHandle
    if ($hwO -ne [IntPtr]::Zero -and $hwO -ne $hMain) { $hOptsSkip = $hwO }
} catch { }

$openAfterUnchecked = 0
$chkOpen = ById 'checkBoxOpenAfterExport' 300 $optsScope
if ($chkOpen -ne $null) {
    try {
        $tp = $chkOpen.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern)
        if ($tp.Current.ToggleState -eq [System.Windows.Automation.ToggleState]::On) {
            $tp.Toggle()
            $openAfterUnchecked = 1
            Start-Sleep -Milliseconds 120
        }
    } catch { }
}
$okVia = Invoke-OrClick $okBtn
Emit 'report-pdf-options' 'ok' ("ok={0} open_after_unchecked={1}" -f $okVia, $openAfterUnchecked)

# ------------------------------------------------------- 5) save file dialog
$hSave = Wait-Dialog $DialogTimeoutMs $hOptsSkip 'report-save'
if ($hSave -eq [IntPtr]::Zero) { Fail 'report-save' 'save-dialog-not-found' }
Start-Sleep -Milliseconds 350

$combo = [IntPtr]::Zero
$hEditS = [IntPtr]::Zero
$saveHop = 'init'
try {
    $dw2 = [System.Windows.Automation.AutomationElement]::FromHandle($hSave)
    $ac = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty,
        'FileNameControlHost')
    $hostEl = $dw2.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $ac)
    if ($hostEl -ne $null) {
        $ec2 = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::Edit)
        $edEl = $hostEl.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $ec2)
        if ($edEl -ne $null -and $edEl.Current.NativeWindowHandle -ne 0) {
            $hEditS = [IntPtr]$edEl.Current.NativeWindowHandle
            $saveHop = 'uia-host'
        } else { $saveHop = 'uia-host-noedit' }
    } else { $saveHop = 'uia-host-miss' }
} catch { $saveHop = 'uia-host-throw' }

if ($hEditS -eq [IntPtr]::Zero) {
    $d1 = [RPSA.U]::FindWindowEx($hSave, [IntPtr]::Zero, 'DUIViewWndClassName', [NullString]::Value)
    if ($d1 -eq [IntPtr]::Zero) { $saveHop = 'dive-duiwnd-miss' }
    else {
        $d2 = [RPSA.U]::FindWindowEx($d1, [IntPtr]::Zero, 'DirectUIHWND', [NullString]::Value)
        if ($d2 -eq [IntPtr]::Zero) { $saveHop = 'dive-dui-miss' }
        else {
            $d3 = [RPSA.U]::FindWindowEx($d2, [IntPtr]::Zero, 'FloatNotifySink', [NullString]::Value)
            if ($d3 -eq [IntPtr]::Zero) { $saveHop = 'dive-sink-miss' }
            else {
                $d4 = [RPSA.U]::FindWindowEx($d3, [IntPtr]::Zero, 'ComboBox', [NullString]::Value)
                if ($d4 -eq [IntPtr]::Zero) { $saveHop = 'dive-combo-miss' }
                else {
                    $combo = $d4
                    $ed4 = [RPSA.U]::FindWindowEx($d4, [IntPtr]::Zero, 'Edit', [NullString]::Value)
                    if ($ed4 -eq [IntPtr]::Zero) { $saveHop = 'dive-edit-miss' }
                    else { $hEditS = $ed4; $saveHop = 'dive' }
                }
            }
        }
    }
}

if ($hEditS -eq [IntPtr]::Zero) {
    try {
        $dw = [System.Windows.Automation.AutomationElement]::FromHandle($hSave)
        $cc = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::ComboBox)
        $ec = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::Edit)
        $all = $dw.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cc)
        $bestY = [double]::MaxValue
        $bestEl = $null
        $bestEdit = $null
        for ($i = 0; $i -lt $all.Count; $i++) {
            $el = $all.Item($i)
            $ed = $el.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $ec)
            if ($ed -eq $null) { continue }
            $y = $el.Current.BoundingRectangle.Y
            if ($y -lt $bestY) { $bestY = $y; $bestEl = $el; $bestEdit = $ed }
        }
        if ($bestEl -ne $null) {
            $combo = [IntPtr]$bestEl.Current.NativeWindowHandle
            if ($bestEdit.Current.NativeWindowHandle -ne 0) {
                $hEditS = [IntPtr]$bestEdit.Current.NativeWindowHandle
                $saveHop = 'uia-combo'
            }
        }
    } catch { }
}

if ($hEditS -eq [IntPtr]::Zero -and ($combo -eq [IntPtr]::Zero -or $combo -eq $null)) {
    $edDirect = [RPSA.U]::GetDlgItem($hSave, 1001)
    if ($edDirect -ne [IntPtr]::Zero) { $combo = $edDirect; $saveHop = 'direct' }
}
if ($hEditS -eq [IntPtr]::Zero -and ($combo -eq [IntPtr]::Zero -or $combo -eq $null)) {
    Fail 'report-save' ("file-name-combo-not-found hop={0}" -f $saveHop)
}
if ($hEditS -eq [IntPtr]::Zero -and $combo -ne [IntPtr]::Zero) {
    $hEditS = [RPSA.U]::FindWindowEx($combo, [IntPtr]::Zero, 'Edit', [NullString]::Value)
}
$fillH = if ($hEditS -ne [IntPtr]::Zero) { $hEditS } else { $combo }
$fillVia = 'none'
$wantPath = $PdfPath.Trim()
$lastGot = ''

function Read-EditText([IntPtr]$hWnd, $elObj) {
    if ($hWnd -ne [IntPtr]::Zero) {
        try {
            $sbR = New-Object System.Text.StringBuilder 1024
            $rOut = [IntPtr]::Zero
            $okR = [RPSA.U]::SendMessageTimeoutBuf($hWnd, 0x000D, [IntPtr]1024, $sbR, 0x0002, 2000, [ref]$rOut)
            if ($okR -ne [IntPtr]::Zero) {
                $tR = $sbR.ToString()
                if (-not [string]::IsNullOrEmpty($tR)) { return $tR }
            }
        } catch { }
    }
    if ($elObj -ne $null) {
        try {
            $vR = $elObj.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
            if ($vR -ne $null) { return [string]$vR }
        } catch { }
    }
    return ''
}

$edEl2 = $null
try {
    if ($hEditS -ne [IntPtr]::Zero) {
        $edEl2 = [System.Windows.Automation.AutomationElement]::FromHandle($hEditS)
    }
} catch { }
$cbEl2 = $null
try {
    if ($combo -ne [IntPtr]::Zero) {
        $cbEl2 = [System.Windows.Automation.AutomationElement]::FromHandle($combo)
    }
} catch { }

# Leg 1: UIA ValuePattern on Edit then ComboBox, verified via Read-EditText
foreach ($elCand in @($edEl2, $cbEl2)) {
    if ($fillVia -ne 'none' -or $elCand -eq $null) { continue }
    try {
        $vp = $elCand.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
        $vp.SetValue($wantPath)
        Start-Sleep -Milliseconds 250
        $lastGot = (Read-EditText $fillH $elCand).Trim()
        if ($lastGot -eq $wantPath) { $fillVia = 'uia-value' }
    } catch { }
}

# Leg 2: Cross-process EM_SETSEL(0,-1) + EM_REPLACESEL (triggers EN_CHANGE on IFileSaveDialog)
if ($fillVia -eq 'none' -and $fillH -ne [IntPtr]::Zero) {
    try {
        $rS = [IntPtr]::Zero
        [void][RPSA.U]::SendMessageTimeoutPtr($fillH, 0x00B1, [IntPtr]::Zero, [IntPtr](-1), 0x0002, 2000, [ref]$rS)
        [void][RPSA.U]::SendMessageTimeoutStr($fillH, 0x00C2, [IntPtr]1, $wantPath, 0x0002, 3000, [ref]$rS)
        Start-Sleep -Milliseconds 250
        $lastGot = (Read-EditText $fillH $edEl2).Trim()
        if ($lastGot -eq $wantPath) { $fillVia = 'em-replacesel' }
    } catch { }
}

# Leg 3: Unconditional Set-Clipboard + EM_SETSEL(0,-1) + WM_PASTE, verified via Read-EditText
if ($fillVia -eq 'none' -and $fillH -ne [IntPtr]::Zero) {
    $oldClip = $null
    $clipOk = $false
    try { $oldClip = Get-Clipboard -Raw; $clipOk = $true } catch { }
    try {
        $rC = [IntPtr]::Zero
        Set-Clipboard -Value $wantPath
        [void][RPSA.U]::SendMessageTimeoutPtr($fillH, 0x00B1, [IntPtr]::Zero, [IntPtr](-1), 0x0002, 2000, [ref]$rC)
        [void][RPSA.U]::SendMessageTimeoutPtr($fillH, 0x0302, [IntPtr]::Zero, [IntPtr]::Zero, 0x0002, 3000, [ref]$rC)
        Start-Sleep -Milliseconds 300
    } catch { }
    if ($clipOk -and $oldClip -ne $null) { try { Set-Clipboard -Value $oldClip } catch { } }
    $lastGot = (Read-EditText $fillH $edEl2).Trim()
    if ($lastGot -eq $wantPath) { $fillVia = 'clipboard' }
}

if ($fillVia -eq 'none') {
    $rCl = [IntPtr]::Zero
    try { [void][RPSA.U]::SendMessageTimeoutPtr($hSave, 0x0010, [IntPtr]::Zero, [IntPtr]::Zero, 0x0002, 1000, [ref]$rCl) } catch { }
    Fail 'report-save' ("filename-verify-failed hop={0} got='{1}'" -f $saveHop, (Esc $lastGot))
}

$saveBtn = [RPSA.U]::GetDlgItem($hSave, 1)
if ($saveBtn -eq [IntPtr]::Zero) { Fail 'report-save' 'save-button-not-found' }
$res0 = [UIntPtr]::Zero
[void][RPSA.U]::SendMessageTimeout($saveBtn, 0x00F5, [UIntPtr]::Zero, [IntPtr]::Zero, 0x0002, 5000, [ref]$res0)

$closeSw = [Diagnostics.Stopwatch]::StartNew()
$replaceHandled = 0
$yesW = -join ([char[]]@(0x662F, 0x28, 0x59, 0x29))
$yesZh = -join ([char[]]@(0x662F))
while ($closeSw.ElapsedMilliseconds -lt 10000 -and [RPSA.U]::IsWindowVisible($hSave)) {
    [RPSA.U]::WMark('gate-save-close')
    if ($replaceHandled -eq 0) {
        $hFg2 = [RPSA.U]::GetForegroundWindow()
        if ($hFg2 -ne [IntPtr]::Zero -and $hFg2 -ne $hSave) {
            $cpid = 0
            [void][RPSA.U]::GetWindowThreadProcessId($hFg2, [ref]$cpid)
            if ($cpid -eq $proc.Id) {
                $hYes = [RPSA.U]::GetDlgItem($hFg2, 6)
                if ($hYes -ne [IntPtr]::Zero) {
                    [void][RPSA.U]::SafeSend($hYes, 0x00F5, [IntPtr]::Zero, [IntPtr]::Zero)
                    $replaceHandled = 1
                } else {
                    try {
                        $cf = [System.Windows.Automation.AutomationElement]::FromHandle($hFg2)
                        $cbtns = $cf.FindAll([System.Windows.Automation.TreeScope]::Descendants,
                                             [System.Windows.Automation.Condition]::TrueCondition)
                        for ($bi = 0; $bi -lt $cbtns.Count; $bi++) {
                            $bnm = ''
                            try { $bnm = [string]$cbtns.Item($bi).Current.Name } catch { }
                            if ($bnm.IndexOf($yesW) -ge 0 -or $bnm -eq $yesZh -or $bnm -eq 'Yes' -or $bnm -eq 'Yes(Y)') {
                                try {
                                    $cbtns.Item($bi).GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
                                    $replaceHandled = 1
                                } catch {
                                    try {
                                        $bh = [IntPtr]$cbtns.Item($bi).Current.NativeWindowHandle
                                        if ($bh -ne [IntPtr]::Zero) {
                                            [void][RPSA.U]::SendMessageTimeout($bh, 0x00F5, [UIntPtr]::Zero, [IntPtr]::Zero, 0x0002, 3000, [ref]$res0)
                                            $replaceHandled = 1
                                        }
                                    } catch { }
                                }
                                break
                            }
                        }
                    } catch { }
                }
            }
        }
    }
    Start-Sleep -Milliseconds 200
}
if ([RPSA.U]::IsWindowVisible($hSave)) {
    Fail 'report-save' ("save-dialog-still-open via={0} hop={1} replace={2}" -f $fillVia, $saveHop, $replaceHandled)
}
Emit 'report-save' 'ok' ("via={0} hop={1} path={2}" -f $fillVia, $saveHop, $PdfPath)

# ------------------------------------------------------- 6) wait for the file
$sw = [Diagnostics.Stopwatch]::StartNew()
$lastSize = -1
$stable = 0
while ($sw.ElapsedMilliseconds -lt $WaitTimeoutMs) {
    [RPSA.U]::WMark('gate-file-wait')
    if (Test-Path -LiteralPath $PdfPath) {
        $sz = (Get-Item -LiteralPath $PdfPath).Length
        if ($sz -gt 0 -and $sz -eq $lastSize) { $stable++ } else { $stable = 0 }
        $lastSize = $sz
        if ($stable -ge 2) {
            Emit 'report-wait' 'ok' ("bytes={0}" -f $sz)
            Emit 'report-done' 'ok'
            exit 0
        }
    }
    Start-Sleep -Milliseconds 500
}
Fail 'report-wait' 'pdf-not-produced'
