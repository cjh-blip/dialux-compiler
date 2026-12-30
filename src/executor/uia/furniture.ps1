## ASCII ONLY. DIALux FurnitureTool driver: Tier B (built-in catalog), Tier A (.3ds import), and Cuboid fallback.
param(
    [Parameter(Mandatory = $true)][string]$Name,
    [Parameter(Mandatory = $true)][double]$Width,
    [Parameter(Mandatory = $true)][double]$Length,
    [Parameter(Mandatory = $true)][double]$Height,
    [Parameter(Mandatory = $true)][double]$CenterX,
    [Parameter(Mandatory = $true)][double]$CenterY,
    [Parameter(Mandatory = $true)][double]$BaseZ,
    [string]$ProcessName = 'DIALux_x64',
    [int]$TargetPid = 0,
    [switch]$NoSave,
    [int]$TimeoutMs = 8000,
    [ValidateSet('cuboid', 'catalog', 'import_3ds')][string]$Mode = 'cuboid',
    [string]$CatalogCategoryB64 = '',
    [string]$CatalogItemB64 = '',
    [string]$CatalogSearchB64 = '',
    [string]$Model3dsPath = '',
    [string]$Model3dsPathB64 = '',
    [double]$RotationZ = 0.0,
    [double]$SizeX = 0.0,
    [double]$SizeY = 0.0,
    [double]$SizeZ = 0.0,
    [switch]$ApplySizeOverride,
    [int]$Retries = 3
)
$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

$script:Inv = [System.Globalization.CultureInfo]::InvariantCulture
$script:LastFieldDiag = ''

if (-not ([System.Management.Automation.PSTypeName]'FU.U').Type) {
Add-Type @"
using System;
using System.Text;
using System.Collections.Generic;
using System.Runtime.InteropServices;
namespace FU {
  public class U {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint f, uint dx, uint dy, uint d, UIntPtr e);
    [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, UIntPtr extra);
    [DllImport("user32.dll")] public static extern bool AttachThreadInput(int a, int b, bool f);
    [DllImport("kernel32.dll")] public static extern int GetCurrentThreadId();
    [DllImport("user32.dll")] public static extern int GetWindowThreadProcessId(IntPtr h, ref int pid);
    [DllImport("user32.dll", CharSet=CharSet.Auto)] public static extern IntPtr FindWindowEx(IntPtr p, IntPtr c, string cls, string win);
    [DllImport("user32.dll")] public static extern IntPtr GetDlgItem(IntPtr h, int id);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll", CharSet=CharSet.Auto)] public static extern int GetClassName(IntPtr h, StringBuilder s, int max);
    [DllImport("user32.dll", SetLastError=true, CharSet=CharSet.Unicode, EntryPoint="SendMessageTimeoutW")]
    public static extern IntPtr SendMessageTimeoutStr(IntPtr h, int m, IntPtr w, string l, int flags, int ms, out IntPtr res);
    [DllImport("user32.dll", SetLastError=true, EntryPoint="SendMessageTimeoutW")]
    public static extern IntPtr SendMessageTimeout(IntPtr h, int m, IntPtr w, IntPtr l, int flags, int ms, out IntPtr res);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, int m, IntPtr w, IntPtr l);
    public delegate bool EnumProc(IntPtr h, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr lParam);
    public static string Cls(IntPtr h) { StringBuilder b = new StringBuilder(256); GetClassName(h, b, 256); return b.ToString(); }
    public static List<IntPtr> Tops() {
      List<IntPtr> r = new List<IntPtr>();
      EnumWindows(delegate(IntPtr h, IntPtr lp) { r.Add(h); return true; }, IntPtr.Zero);
      return r;
    }
  }
}
"@
}

function FromCodes([int[]]$codes) {
    return -join ($codes | ForEach-Object { [char]$_ })
}
function FromB64([string]$b64) {
    if ([string]::IsNullOrEmpty($b64)) { return '' }
    return [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String($b64))
}

# Verified Chinese UI labels constructed strictly from Unicode code points (ASCII-only source).
$S_MORE_OBJECTS = FromCodes @(0x66F4, 0x591A, 0x7269, 0x4EF6)
$S_CATALOG      = FromCodes @(0x5BF9, 0x8C61, 0x76EE, 0x5F55)
$S_APPLY        = FromCodes @(0x5957, 0x7528)
$S_IMPORT       = FromCodes @(0x5BFC, 0x5165)
$S_CUBOID       = FromCodes @(0x7ACB, 0x65B9, 0x4F53)
$S_OK           = FromCodes @(0x786E, 0x5B9A)
$S_YES          = FromCodes @(0x662F)

function Emit([string]$name, [string]$status, [string]$detail = '') {
    [Console]::Out.WriteLine(("STEP {0} {1} {2}" -f $name, $status, $detail))
    [Console]::Out.Flush()
}
function EscOnce {
    [FU.U]::keybd_event(0x1B, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 100
    [FU.U]::keybd_event(0x1B, 0, 2, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 120
}
function Cancel-FileDialogs([int]$ownerPid) {
    if ($ownerPid -le 0) { return }
    foreach ($h in [FU.U]::Tops()) {
        if (-not [FU.U]::IsWindowVisible($h)) { continue }
        $dpid = 0; [void][FU.U]::GetWindowThreadProcessId($h, [ref]$dpid)
        if ($dpid -ne $ownerPid) { continue }
        if ([FU.U]::Cls($h) -eq '#32770' -and [FU.U]::GetDlgItem($h, 2) -ne [IntPtr]::Zero) {
            $r2 = [IntPtr]::Zero
            [void][FU.U]::SendMessageTimeout([FU.U]::GetDlgItem($h, 2), 0x00F5, [IntPtr]::Zero, [IntPtr]::Zero, 0x0002, 3000, [ref]$r2)
        }
    }
    Start-Sleep -Milliseconds 350
}
function Fail([string]$name, [string]$detail) {
    if ($script:ProcId -gt 0) { Cancel-FileDialogs $script:ProcId }
    EscOnce
    Emit $name 'fail' $detail
    exit 1
}
function Fmt([double]$v) {
    return $v.ToString('0.###', $script:Inv)
}
function CleanNumStr([string]$s) {
    if ([string]::IsNullOrEmpty($s)) { return '' }
    $t = $s.Trim()
    $t = $t.Replace([string][char]0x2212, '-')
    $t = $t.Replace([string][char]0x00B0, '')
    $t = $t -replace '\s*(m|deg)$', ''
    return $t.Trim()
}
function SameNum([string]$a, [string]$b, [switch]$Angle) {
    try {
        $da = [double]::Parse((CleanNumStr $a), [System.Globalization.NumberStyles]::Float, $script:Inv)
        $db = [double]::Parse((CleanNumStr $b), [System.Globalization.NumberStyles]::Float, $script:Inv)
        if ($Angle) {
            $diff = [math]::Abs((($da - $db) % 360.0))
            if ($diff -gt 180.0) { $diff = 360.0 - $diff }
            return ($diff -lt 0.5)
        }
        return ([math]::Abs($da - $db) -lt 0.005)
    } catch {
        return ($a -eq $b)
    }
}
function GetByIdIn([object]$scope, [string]$id, [int]$ms = 1500) {
    if ($scope -eq $null) { return $null }
    $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $id)
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($sw.ElapsedMilliseconds -lt $ms) {
        try {
            $el = $scope.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
            if ($el -ne $null) { return $el }
        } catch { }
        Start-Sleep -Milliseconds 120
    }
    return $null
}
function ById([string]$id, [int]$ms = $TimeoutMs) {
    return GetByIdIn $script:main $id $ms
}
function SetValue([object]$el, [string]$value) {
    $el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue($value)
}
function ReadValue([object]$el) {
    if ($el -eq $null) { return $null }
    try { return [string]$el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value } catch { return $null }
}
function ClickPoint([int]$x, [int]$y) {
    [void][FU.U]::SetCursorPos($x, $y)
    Start-Sleep -Milliseconds 150
    [FU.U]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
    [FU.U]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
}
function ClickEl([object]$el) {
    if ($el -eq $null) { return 'null' }
    try { $el.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke(); return 'invoke' } catch { }
    try {
        $r = $el.Current.BoundingRectangle
        if ($r.Width -gt 0 -and $r.Height -gt 0) {
            ClickPoint ([int]($r.X + $r.Width / 2.0)) ([int]($r.Y + $r.Height / 2.0))
            return 'mouse'
        }
    } catch { }
    return 'fail'
}
function SetFgHandle([IntPtr]$h) {
    if ($h -eq [IntPtr]::Zero) { return }
    $hFg = [FU.U]::GetForegroundWindow()
    $tidFg = 0
    if ($hFg -ne [IntPtr]::Zero) { [void][FU.U]::GetWindowThreadProcessId($hFg, [ref]$tidFg) }
    $tidMe = [FU.U]::GetCurrentThreadId()
    $attached = $false
    if ($tidFg -ne 0 -and $tidFg -ne $tidMe) {
        $attached = [FU.U]::AttachThreadInput($tidMe, $tidFg, $true)
    }
    [void][FU.U]::SetForegroundWindow($h)
    if ($attached) { [void][FU.U]::AttachThreadInput($tidMe, $tidFg, $false) }
    Start-Sleep -Milliseconds 350
}
function SetFgEl([object]$el) {
    if ($el -eq $null) { return }
    try {
        $h = [IntPtr]$el.Current.NativeWindowHandle
        if ($h -ne [IntPtr]::Zero) { SetFgHandle $h }
    } catch { }
}

# Measured commit-jitter guard: after ValuePattern.SetValue, kick focus to a
# sibling control so WPF commits the numeric value, then re-read and verify.
function Set-FieldWithKick([string]$id, [string]$targetStr, [string]$kickId, [switch]$Angle) {
    $script:LastFieldDiag = ''
    $el = ById $id 2500
    if ($el -eq $null) {
        $script:LastFieldDiag = ($id + '=missing')
        return $false
    }
    $kickEl = $null
    if (-not [string]::IsNullOrEmpty($kickId) -and $kickId -ne $id) {
        $kickEl = ById $kickId 800
    }
    $lastRv = $null
    for ($si = 1; $si -le 3; $si++) {
        try { SetValue $el $targetStr } catch { }
        Start-Sleep -Milliseconds 180
        if ($kickEl -ne $null) {
            try { $kickEl.SetFocus() } catch { }
        }
        Start-Sleep -Milliseconds 280
        $rv = ReadValue $el
        $lastRv = $rv
        if ($rv -ne $null -and (SameNum $rv $targetStr -Angle:$Angle)) {
            $script:LastFieldDiag = ''
            return $true
        }
    }
    $gotStr = if ($lastRv -eq $null) { 'null' } else { $lastRv }
    $script:LastFieldDiag = ("{0}(want={1},got={2})" -f $id, $targetStr, $gotStr)
    return $false
}

function Find-FileDialog([int]$ownerPid, [int]$ms = 12000) {
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($sw.ElapsedMilliseconds -lt $ms) {
        $prev = [IntPtr]::Zero
        while ($true) {
            $h = [FU.U]::FindWindowEx([IntPtr]::Zero, $prev, '#32770', [NullString]::Value)
            if ($h -eq [IntPtr]::Zero) { break }
            $prev = $h
            $dpid = 0; [void][FU.U]::GetWindowThreadProcessId($h, [ref]$dpid)
            if ($dpid -eq $ownerPid -and [FU.U]::IsWindowVisible($h)) {
                if ([FU.U]::GetDlgItem($h, 1) -ne [IntPtr]::Zero -and [FU.U]::GetDlgItem($h, 1148) -ne [IntPtr]::Zero) {
                    return $h
                }
            }
        }
        Start-Sleep -Milliseconds 200
    }
    return [IntPtr]::Zero
}

function Ensure-CatalogWindow {
    $wins = $script:root.FindAll([System.Windows.Automation.TreeScope]::Children, $script:pc)
    foreach ($w in $wins) {
        try { if ($w.Current.Name -eq $S_CATALOG) { return $w } } catch { }
    }
    # Locate the "More objects..." Hyperlink in the object flyout panel; click FurnitureCatalog if needed.
    $hlCond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Hyperlink)
    $link = $null
    $hls = $script:main.FindAll([System.Windows.Automation.TreeScope]::Descendants, $hlCond)
    for ($i = 0; $i -lt $hls.Count; $i++) {
        try {
            $nm = [string]$hls.Item($i).Current.Name
            if ($nm.Contains($S_MORE_OBJECTS)) { $link = $hls.Item($i); break }
        } catch { }
    }
    if ($link -eq $null) {
        $fc = ById 'FurnitureCatalog' 3000
        if ($fc -ne $null) {
            [void](ClickEl $fc)
            Start-Sleep -Milliseconds 1000
        }
        $hls = $script:main.FindAll([System.Windows.Automation.TreeScope]::Descendants, $hlCond)
        for ($i = 0; $i -lt $hls.Count; $i++) {
            try {
                $nm = [string]$hls.Item($i).Current.Name
                if ($nm.Contains($S_MORE_OBJECTS)) { $link = $hls.Item($i); break }
            } catch { }
        }
    }
    if ($link -ne $null) {
        [void](ClickEl $link)
        Start-Sleep -Milliseconds 1500
    }
    $sw = [Diagnostics.Stopwatch]::StartNew()
    while ($sw.ElapsedMilliseconds -lt 6000) {
        $wins = $script:root.FindAll([System.Windows.Automation.TreeScope]::Children, $script:pc)
        foreach ($w in $wins) {
            try { if ($w.Current.Name -eq $S_CATALOG) { return $w } } catch { }
        }
        Start-Sleep -Milliseconds 250
    }
    return $null
}

function Find-CatButton([object]$cat, [string]$catName) {
    $bc = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Button)
    $lblCond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty, '_lbl')
    $btns = $cat.FindAll([System.Windows.Automation.TreeScope]::Descendants, $bc)
    for ($i = 0; $i -lt $btns.Count; $i++) {
        $b = $btns.Item($i)
        try {
            $t = $b.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $lblCond)
            if ($t -ne $null -and [string]$t.Current.Name -eq $catName) { return $b }
        } catch { }
    }
    return $null
}

function Find-CatalogListItem([object]$cat, [string]$itemName) {
    $list = GetByIdIn $cat '_listSelection' 3000
    if ($list -eq $null) { return $null }
    $lic = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::ListItem)
    $tc = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Text)
    $lis = $list.FindAll([System.Windows.Automation.TreeScope]::Descendants, $lic)
    $ciFallback = $null
    for ($i = 0; $i -lt $lis.Count; $i++) {
        $li = $lis.Item($i)
        try {
            $t = $li.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $tc)
            if ($t -ne $null) {
                $tn = [string]$t.Current.Name
                if ($tn -eq $itemName) { return $li }
                if ($ciFallback -eq $null -and $tn.Equals($itemName, [System.StringComparison]::OrdinalIgnoreCase)) {
                    $ciFallback = $li
                }
            }
        } catch { }
    }
    return $ciFallback
}

function Find-NamedButton([object]$scope, [string]$label) {
    $bc = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Button)
    $btns = $scope.FindAll([System.Windows.Automation.TreeScope]::Descendants, $bc)
    for ($i = 0; $i -lt $btns.Count; $i++) {
        $b = $btns.Item($i)
        try { if ([string]$b.Current.Name -eq $label) { return $b } } catch { }
    }
    return $null
}

function Place-ActiveObject([string]$tierTag, [switch]$WriteSize) {
    SetFgEl $script:main
    $drawPoint = ById 'aid_DrawPoint' 3000
    $render = ById '_renderHost' 3000
    if ($drawPoint -eq $null -or $render -eq $null) {
        Fail 'furniture-position' ('point-tool-or-render-host-missing tier=' + $tierTag)
    }
    $placedOk = $false
    for ($attempt = 1; $attempt -le $Retries -and -not $placedOk; $attempt++) {
        try {
            $drawPoint.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
            Start-Sleep -Milliseconds 300
            $rect = $render.Current.BoundingRectangle
            $clickX = [int]($rect.X + ($rect.Width / 2.0) + (($attempt - 1) * 40))
            $clickY = [int]($rect.Y + ($rect.Height / 2.0) + (($attempt - 1) * -30))
            ClickPoint $clickX $clickY
            Start-Sleep -Milliseconds 1100
        } catch {
            EscOnce
            continue
        }
        $xProbe = ById 'PositionVectorControl_X' 2200
        if ($xProbe -ne $null) { $placedOk = $true } else { EscOnce }
    }
    if (-not $placedOk) {
        Fail 'furniture-position' ('position-controls-missing-after-point tier=' + $tierTag)
    }

    if ($WriteSize) {
        if ($SizeX -gt 0.0) { [void](Set-FieldWithKick 'SizeVectorControl_X' (Fmt $SizeX) 'SizeVectorControl_Y') }
        if ($SizeY -gt 0.0) { [void](Set-FieldWithKick 'SizeVectorControl_Y' (Fmt $SizeY) 'SizeVectorControl_Z') }
        if ($SizeZ -gt 0.0) { [void](Set-FieldWithKick 'SizeVectorControl_Z' (Fmt $SizeZ) 'SizeVectorControl_X') }
    }

    if ($tierTag -ne 'Cuboid' -or [math]::Abs($RotationZ) -gt 0.001) {
        $rotXEl = ById 'RotationVectorControl_X' 400
        if ($rotXEl -ne $null) {
            $curRX = ''
            try { $curRX = $rotXEl.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value } catch { }
            if (-not (SameNum $curRX '0' -Angle)) {
                $okRX = Set-FieldWithKick 'RotationVectorControl_X' '0' 'RotationVectorControl_Y' -Angle
                if (-not $okRX) { Emit 'furniture-rot-warn' 'ok' ('axis=X val=' + $curRX + ' tier=' + $tierTag) }
            }
        }
        $rotYEl = ById 'RotationVectorControl_Y' 400
        if ($rotYEl -ne $null) {
            $curRY = ''
            try { $curRY = $rotYEl.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value } catch { }
            if (-not (SameNum $curRY '0' -Angle)) {
                $okRY = Set-FieldWithKick 'RotationVectorControl_Y' '0' 'RotationVectorControl_Z' -Angle
                if (-not $okRY) { Emit 'furniture-rot-warn' 'ok' ('axis=Y val=' + $curRY + ' tier=' + $tierTag) }
            }
        }
        $rotEl = ById 'RotationVectorControl_Z' 1500
        if ($rotEl -ne $null) {
            [void](Set-FieldWithKick 'RotationVectorControl_Z' (Fmt $RotationZ) 'PositionVectorControl_X' -Angle)
        }
    }

    $okX = Set-FieldWithKick 'PositionVectorControl_X' (Fmt $CenterX) 'PositionVectorControl_Y'
    $okY = Set-FieldWithKick 'PositionVectorControl_Y' (Fmt $CenterY) 'PositionVectorControl_Z'
    $okZ = Set-FieldWithKick 'PositionVectorControl_Z' (Fmt $BaseZ) 'PositionVectorControl_X'
    if (-not ($okX -and $okY -and $okZ)) {
        $diagSuffix = if ([string]::IsNullOrEmpty($script:LastFieldDiag)) { '' } else { ' ' + $script:LastFieldDiag }
        Fail 'furniture-position' ('position-set-unconfirmed tier=' + $tierTag + $diagSuffix)
    }

    Emit 'furniture-position' 'ok' ('tier=' + $tierTag + ' rot=' + (Fmt $RotationZ))
}

function Dismiss-ImportConfirmation([int]$ownerPid) {
    # Defensive check for optional 3DS scale/unit confirmation dialog after file Open.
    $okNames = @($S_OK, $S_APPLY, $S_IMPORT, $S_YES, 'OK', 'Apply', 'Import', 'Yes')
    Start-Sleep -Milliseconds 1200
    $wins = $script:root.FindAll([System.Windows.Automation.TreeScope]::Children, $script:pc)
    foreach ($w in $wins) {
        try {
            $wh = [IntPtr]$w.Current.NativeWindowHandle
            if ($wh -eq $script:hMain -or [string]$w.Current.Name -eq $S_CATALOG) { continue }
            $bc = New-Object System.Windows.Automation.PropertyCondition(
                [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
                [System.Windows.Automation.ControlType]::Button)
            $btns = $w.FindAll([System.Windows.Automation.TreeScope]::Descendants, $bc)
            for ($i = 0; $i -lt $btns.Count; $i++) {
                $bn = ''
                try { $bn = [string]$btns.Item($i).Current.Name } catch { }
                if ($okNames -contains $bn.Trim()) {
                    [void](ClickEl $btns.Item($i))
                    Start-Sleep -Milliseconds 1000
                    return $true
                }
            }
        } catch { }
    }
    return $false
}

# =========================================================
# 1. Attach to target DIALux process & largest top-level frame
# =========================================================
$script:ProcId = 0
$proc = $null
if ($TargetPid -gt 0) {
    $proc = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
    if ($proc -eq $null) { $TargetPid = 0 }
}
if ($TargetPid -eq 0) {
    $cands = @(Get-Process -Name $ProcessName -ErrorAction SilentlyContinue | Sort-Object StartTime -Descending)
    $proc = $cands | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
    if ($proc -eq $null -and $cands.Count -gt 0) {
        $proc = $cands | Select-Object -First 1
    }
}
if ($proc -eq $null) { Fail 'furniture-tool' 'no-window-process' }
$script:ProcId = $proc.Id

$script:root = [System.Windows.Automation.AutomationElement]::RootElement
$script:pc = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $proc.Id)
$script:main = $null
$mainArea = 0
$kids = $script:root.FindAll([System.Windows.Automation.TreeScope]::Children, $script:pc)
for ($ki = 0; $ki -lt $kids.Count; $ki++) {
    $ke = $kids.Item($ki)
    try {
        $kr = $ke.Current.BoundingRectangle
        $ka = [double]$kr.Width * [double]$kr.Height
        if ($ka -gt $mainArea) { $mainArea = $ka; $script:main = $ke }
    } catch { }
}
if ($script:main -eq $null) { Fail 'furniture-tool' 'main-window-not-found' }

$script:hMain = [IntPtr]::Zero
try { $script:hMain = [IntPtr]$script:main.Current.NativeWindowHandle } catch { }
if ($script:hMain -eq [IntPtr]::Zero) { $script:hMain = [IntPtr]$proc.MainWindowHandle }
SetFgHandle $script:hMain

# =========================================================
# 2. Ensure FurnitureTool is active
# =========================================================
# Note: Luminaire tool ALSO exposes aid_DrawPoint, so check furniture-exclusive controls only.
$toolReady = ((ById 'FurnitureCatalog' 1200) -ne $null) -or ((ById 'CuboidWidth' 1200) -ne $null)
if (-not $toolReady) {
    $construction = ById 'MenuGotoConstructionMode'
    if ($construction -eq $null) { Fail 'furniture-tool' 'construction-menu-missing' }
    try { $construction.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Collapse() } catch { }
    $construction.GetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern).Expand()
    Start-Sleep -Milliseconds 600
    $furnitureTool = ById 'MenuGotoShowFurnitureTool'
    if ($furnitureTool -eq $null) { Fail 'furniture-tool' 'furniture-menu-item-missing' }
    $furnitureTool.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
    Start-Sleep -Milliseconds 1000
    $toolReady = ((ById 'FurnitureCatalog' 2500) -ne $null) -or ((ById 'CuboidWidth' 2000) -ne $null)
    if (-not $toolReady) { Fail 'furniture-tool' 'furniture-tool-not-active' }
}
Emit 'furniture-tool' 'ok' ('pid=' + $proc.Id + ' mode=' + $Mode)

$floor = ById 'buttonFloorPlan' 1000
if ($floor -ne $null) {
    $hasToggle = $false
    $stateAfter = 'unknown'
    $floorEnabled = $false
    try { $floorEnabled = [bool]$floor.Current.IsEnabled } catch { }
    try {
        $tp = $floor.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern)
        $hasToggle = $true
        if ($tp.Current.ToggleState -ne [System.Windows.Automation.ToggleState]::On) {
            $tp.Toggle()
            Start-Sleep -Milliseconds 300
        }
        $stateAfter = [string]$tp.Current.ToggleState
    } catch { }
    if ((-not $hasToggle) -and $floorEnabled) {
        [void](ClickEl $floor)
        $stateAfter = 'clicked'
    }
    Emit 'furniture-floorplan' 'ok' ('toggle=' + $hasToggle + ' state=' + $stateAfter + ' enabled=' + $floorEnabled)
    Start-Sleep -Milliseconds 700
}
$viewAll = ById 'CadCommandButtonViewAll' 1000
if ($viewAll -ne $null) {
    try { $viewAll.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke() } catch { }
    Start-Sleep -Milliseconds 700
}

# =========================================================
# 3. Mode dispatch: Tier B (catalog) / Tier A (import_3ds) / Cuboid
# =========================================================
$hitTier = 'Cuboid'

if ($Mode -eq 'catalog') {
    $catName = FromB64 $CatalogCategoryB64
    $itemName = FromB64 $CatalogItemB64
    $searchText = FromB64 $CatalogSearchB64
    if ([string]::IsNullOrEmpty($searchText)) { $searchText = $itemName }
    if ([string]::IsNullOrEmpty($itemName)) { Fail 'furniture-catalog' 'catalog-item-empty' }

    $cat = Ensure-CatalogWindow
    if ($cat -eq $null) { Fail 'furniture-catalog' 'catalog-window-unavailable' }
    SetFgEl $cat

    if (-not [string]::IsNullOrEmpty($catName)) {
        $catBtn = Find-CatButton $cat $catName
        if ($catBtn -ne $null) {
            [void](ClickEl $catBtn)
            Start-Sleep -Milliseconds 800
        }
    }

    $searchEl = GetByIdIn $cat 'PART_TextBox' 3000
    if ($searchEl -eq $null) { Fail 'furniture-catalog' 'catalog-search-box-missing' }
    try { SetValue $searchEl $searchText } catch { Fail 'furniture-catalog' 'catalog-search-set-failed' }
    Start-Sleep -Milliseconds 700

    $li = Find-CatalogListItem $cat $itemName
    if ($li -eq $null) { Fail 'furniture-catalog' 'catalog-item-not-found' }
    try { $li.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select() } catch { [void](ClickEl $li) }
    Start-Sleep -Milliseconds 350

    $applyBtn = Find-NamedButton $cat $S_APPLY
    if ($applyBtn -eq $null) { Fail 'furniture-catalog' 'catalog-apply-button-missing' }
    $applyEnabled = $false
    try { $applyEnabled = [bool]$applyBtn.Current.IsEnabled } catch { }
    if (-not $applyEnabled) { Fail 'furniture-catalog' 'catalog-apply-disabled' }
    [void](ClickEl $applyBtn)
    Start-Sleep -Milliseconds 700
    Emit 'furniture-catalog' 'ok' 'tier=B'

    Place-ActiveObject 'B' -WriteSize:$ApplySizeOverride
    $hitTier = 'B'
}
elseif ($Mode -eq 'import_3ds') {
    $path3ds = FromB64 $Model3dsPathB64
    if ([string]::IsNullOrEmpty($path3ds)) { $path3ds = $Model3dsPath }
    if ([string]::IsNullOrEmpty($path3ds) -or -not (Test-Path -LiteralPath $path3ds -PathType Leaf)) {
        Fail 'furniture-import' 'model-3ds-file-missing'
    }
    $full3ds = (Resolve-Path -LiteralPath $path3ds).Path

    Cancel-FileDialogs $proc.Id
    $hDlg = [IntPtr]::Zero

    # Entry 1 (measured): FurnitureImport icon button in the FurnitureCatalog object flyout.
    $impBtn = ById 'FurnitureImport' 1200
    if ($impBtn -eq $null) {
        $flyoutList = ById 'CatalogListBox' 400
        if ($flyoutList -eq $null) {
            $fc = ById 'FurnitureCatalog' 2500
            if ($fc -ne $null) {
                [void](ClickEl $fc)
                Start-Sleep -Milliseconds 900
            }
        }
        $impBtn = ById 'FurnitureImport' 2000
    }
    if ($impBtn -ne $null) {
        [void](ClickEl $impBtn)
        $hDlg = Find-FileDialog $proc.Id 8000
    }

    # Entry 2 (measured): [Import] button inside the Object Catalog window.
    if ($hDlg -eq [IntPtr]::Zero) {
        $cat = Ensure-CatalogWindow
        if ($cat -ne $null) {
            SetFgEl $cat
            $catImp = Find-NamedButton $cat $S_IMPORT
            if ($catImp -ne $null) {
                [void](ClickEl $catImp)
                $hDlg = Find-FileDialog $proc.Id 10000
            }
        }
    }
    if ($hDlg -eq [IntPtr]::Zero) { Fail 'furniture-import' 'import-file-dialog-not-found' }

    # Fill full path via SMTO_ABORTIFHUNG WM_SETTEXT into combo 1148 inner Edit, then click Open (id=1).
    $hCombo = [FU.U]::GetDlgItem($hDlg, 1148)
    $hEdit = [IntPtr]::Zero
    if ($hCombo -ne [IntPtr]::Zero) {
        $hInner = [FU.U]::FindWindowEx($hCombo, [IntPtr]::Zero, 'ComboBox', [NullString]::Value)
        if ($hInner -ne [IntPtr]::Zero) {
            $hEdit = [FU.U]::FindWindowEx($hInner, [IntPtr]::Zero, 'Edit', [NullString]::Value)
        }
        if ($hEdit -eq [IntPtr]::Zero) {
            $hEdit = [FU.U]::FindWindowEx($hCombo, [IntPtr]::Zero, 'Edit', [NullString]::Value)
        }
    }
    if ($hEdit -eq [IntPtr]::Zero) { Fail 'furniture-import' 'import-filename-edit-missing' }
    $resPtr = [IntPtr]::Zero
    [void][FU.U]::SendMessageTimeoutStr($hEdit, 0x000C, [IntPtr]::Zero, $full3ds, 0x0002, 3000, [ref]$resPtr)
    Start-Sleep -Milliseconds 500

    $hOpen = [FU.U]::GetDlgItem($hDlg, 1)
    if ($hOpen -eq [IntPtr]::Zero) { Fail 'furniture-import' 'import-open-button-missing' }
    [void][FU.U]::PostMessage($hOpen, 0x00F5, [IntPtr]::Zero, [IntPtr]::Zero)
    Start-Sleep -Milliseconds 1200
    if ([FU.U]::IsWindowVisible($hDlg)) {
        $rOpen = [IntPtr]::Zero
        [void][FU.U]::SendMessageTimeout($hOpen, 0x00F5, [IntPtr]::Zero, [IntPtr]::Zero, 0x0002, 8000, [ref]$rOpen)
    }

    $swClose = [Diagnostics.Stopwatch]::StartNew()
    while ($swClose.ElapsedMilliseconds -lt 10000 -and [FU.U]::IsWindowVisible($hDlg)) {
        Start-Sleep -Milliseconds 250
    }
    if ([FU.U]::IsWindowVisible($hDlg)) {
        Fail 'furniture-import' 'import-file-dialog-stuck'
    }

    [void](Dismiss-ImportConfirmation $proc.Id)
    Emit 'furniture-import' 'ok' 'tier=A'

    Place-ActiveObject 'A' -WriteSize:$ApplySizeOverride
    $hitTier = 'A'
}
else {
    # Cuboid mode: ensure Cuboid controls are visible (switch back from catalog/3ds if needed).
    $widthEl = ById 'CuboidWidth' 1500
    if ($widthEl -eq $null) {
        $list = ById 'CatalogListBox' 500
        if ($list -eq $null) {
            $fc = ById 'FurnitureCatalog' 2500
            if ($fc -ne $null) {
                [void](ClickEl $fc)
                Start-Sleep -Milliseconds 800
                $list = ById 'CatalogListBox' 2000
            }
        }
        if ($list -ne $null) {
            $lic = New-Object System.Windows.Automation.PropertyCondition(
                [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
                [System.Windows.Automation.ControlType]::ListItem)
            $lis = $list.FindAll([System.Windows.Automation.TreeScope]::Descendants, $lic)
            for ($i = 0; $i -lt $lis.Count; $i++) {
                $li = $lis.Item($i)
                try {
                    $lid = [string]$li.Current.AutomationId
                    $lnm = [string]$li.Current.Name
                    if ($lid.StartsWith('Basic') -and $lnm -eq $S_CUBOID) {
                        try { $li.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select() } catch { [void](ClickEl $li) }
                        Start-Sleep -Milliseconds 600
                        break
                    }
                } catch { }
            }
        }
        $widthEl = ById 'CuboidWidth' 2500
        if ($widthEl -eq $null) {
            EscOnce
            Start-Sleep -Milliseconds 300
            $widthEl = ById 'CuboidWidth' 1500
        }
    }
    $lengthEl = ById 'CuboidLength' 2500
    $heightEl = ById 'CuboidHeight' 2500
    if ($widthEl -eq $null -or $lengthEl -eq $null -or $heightEl -eq $null) {
        Fail 'furniture-dimensions' 'cuboid-dimension-control-missing'
    }
    $wOk = Set-FieldWithKick 'CuboidWidth' (Fmt $Width) 'CuboidLength'
    $lOk = Set-FieldWithKick 'CuboidLength' (Fmt $Length) 'CuboidHeight'
    $hOk = Set-FieldWithKick 'CuboidHeight' (Fmt $Height) 'CuboidWidth'
    if (-not ($wOk -and $lOk -and $hOk)) {
        $diagSuffix = if ([string]::IsNullOrEmpty($script:LastFieldDiag)) { '' } else { ' ' + $script:LastFieldDiag }
        Fail 'furniture-dimensions' ('cuboid-dimension-set-failed' + $diagSuffix)
    }
    Emit 'furniture-dimensions' 'ok'

    Place-ActiveObject 'Cuboid'
    $hitTier = 'Cuboid'
}

$nameEl = ById 'EditableName' 1200
if ($nameEl -ne $null) {
    try { SetValue $nameEl $Name } catch { }
}
$objectName = ById 'ArrangementObjectName' 1000
if ($objectName -ne $null) {
    try { SetValue $objectName $Name } catch { }
}
Emit 'furniture-tier' 'ok' ('tier=' + $hitTier)

if ($NoSave) {
    Emit 'furniture-save' 'ok' 'skip=no-save'
    Emit 'furniture-done' 'ok' ('tier=' + $hitTier)
    exit 0
}
$save = ById 'Save' 2000
if ($save -eq $null) { Fail 'furniture-save' 'save-button-missing' }
try { $save.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke() } catch { Fail 'furniture-save' 'save-invoke-failed' }
Start-Sleep -Milliseconds 1000
Emit 'furniture-save' 'ok'
Emit 'furniture-done' 'ok' ('tier=' + $hitTier)
