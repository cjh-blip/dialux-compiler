## report_page_dump.ps1 -- READ-ONLY evidence dump for the DIALux report page
## and the Windows print dialog. It never acts: no click, no choose, no write,
## no mouse, no action message. It only reads properties (UIA Current, MSAA
## acc*, Win32 class/text/rect, default printer) so one real-machine run can
## settle two open questions:
##   (1) what buttons live on the report toolbar (is there a SaveAs / export
##       button next to ButtonPrintDocument);
##   (2) what the print dialog actually contains right now: its class, its
##       child controls, the printer list items, and which item is chosen
##       (is "Microsoft Print to PDF" present and chosen).
##
## Usage:
##   Scope 'toolbar'     -> report page already open. Dumps the anchor plus all
##                          Button and TabItem controls in the main window.
##   Scope 'printdialog' -> the print (or save) dialog already open. Dumps the
##                          top #32770 dialog, its child controls, the printer
##                          list (MSAA + UIA ListItem), and the default printer.
##   powershell -NoProfile -ExecutionPolicy Bypass -File report_page_dump.ps1 `
##       -Scope toolbar -OutFile dumps/report_toolbar.tsv
##
## ASCII ONLY (PS 5.1 reads a non-ASCII .ps1 as GBK and dies on braces).
param(
    [string]$ProcessName = 'DIALux_x64',
    [int]$TargetPid = 0,
    [ValidateSet('toolbar', 'printdialog')][string]$Scope = 'toolbar',
    [string]$OutFile = ''
)
$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

if (-not ([System.Management.Automation.PSTypeName]'DUMP.U').Type) {
$csSource = @"
using System;
using System.Text;
using System.Runtime.InteropServices;
using System.Collections.Generic;
namespace DUMP {
  public class U {
    public delegate bool EnumProc(IntPtr h, IntPtr l);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr l);
    [DllImport("user32.dll")] public static extern bool EnumChildWindows(IntPtr p, EnumProc cb, IntPtr l);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetClassNameW(IntPtr h, StringBuilder s, int max);
    [DllImport("user32.dll", CharSet=CharSet.Auto)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int max);
    [DllImport("user32.dll")] public static extern int GetDlgCtrlID(IntPtr h);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("winspool.drv", CharSet=CharSet.Unicode, SetLastError=true)]
    public static extern bool GetDefaultPrinterW(StringBuilder s, ref int n);
    [DllImport("oleacc.dll")]
    private static extern int AccessibleObjectFromWindow(IntPtr h, uint id, ref Guid iid, [MarshalAs(UnmanagedType.IUnknown)] out object o);
    public static object Msaa(IntPtr h) {
      object o;
      Guid iid = new Guid("00020400-0000-0000-C000-000000000046");
      int hr = AccessibleObjectFromWindow(h, 0xFFFFFFFC, ref iid, out o);
      if (hr != 0 || o == null) return null;
      return o;
    }
    public static List<IntPtr> Tops() {
      var l = new List<IntPtr>();
      EnumWindows(delegate(IntPtr h, IntPtr x) { l.Add(h); return true; }, IntPtr.Zero);
      return l;
    }
    public static List<IntPtr> Kids(IntPtr p) {
      var l = new List<IntPtr>();
      EnumChildWindows(p, delegate(IntPtr h, IntPtr x) { l.Add(h); return true; }, IntPtr.Zero);
      return l;
    }
  }
}
"@
    Add-Type -TypeDefinition $csSource
}

function Emit([string]$line) {
    [Console]::Out.WriteLine($line)
    if ($OutFile -ne '') {
        try { Add-Content -LiteralPath $OutFile -Value $line -Encoding UTF8 } catch { }
    }
}
function Esc([string]$s) {
    if ($null -eq $s) { return '' }
    $s = $s -replace "[\r\n\t]+", ' '
    $s = $s -replace "'", "''"
    return $s.Trim()
}
function Get-Cls([IntPtr]$h) {
    $sb = New-Object System.Text.StringBuilder 512
    [void][DUMP.U]::GetClassNameW($h, $sb, 512)
    return $sb.ToString()
}
function Get-Txt([IntPtr]$h) {
    $sb = New-Object System.Text.StringBuilder 2048
    [void][DUMP.U]::GetWindowText($h, $sb, 2048)
    return $sb.ToString()
}
function Get-HwndRect([IntPtr]$h) {
    try {
        $e = [System.Windows.Automation.AutomationElement]::FromHandle($h)
        $r = $e.Current.BoundingRectangle
        return ('{0},{1},{2},{3}' -f [int]$r.X, [int]$r.Y, [int]$r.Width, [int]$r.Height)
    } catch { return 'na' }
}
function Get-UiaRect($e) {
    try {
        $r = $e.Current.BoundingRectangle
        return ('{0},{1},{2},{3}' -f [int]$r.X, [int]$r.Y, [int]$r.Width, [int]$r.Height)
    } catch { return 'na' }
}
function Get-UiaName($e) {
    try { return (Esc ([string]$e.Current.Name)) } catch { return '' }
}
function Get-UiaAid($e) {
    try { return (Esc ([string]$e.Current.AutomationId)) } catch { return '' }
}
function Get-UiaEnabled($e) {
    try { if ($e.Current.IsEnabled) { return '1' } else { return '0' } } catch { return '?' }
}
function Get-DefaultPrinter {
    $sb = New-Object System.Text.StringBuilder 512
    $n = 512
    if ([DUMP.U]::GetDefaultPrinterW($sb, [ref]$n)) { return (Esc $sb.ToString()) }
    return 'unavailable'
}
function Get-MainWindow([int]$pid0) {
    $root = [System.Windows.Automation.AutomationElement]::RootElement
    $pc = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $pid0)
    $tops = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $pc)
    $best = $null
    $bestArea = 0.0
    for ($i = 0; $i -lt $tops.Count; $i++) {
        $e = $tops.Item($i)
        $r = $null
        try { $r = $e.Current.BoundingRectangle } catch { }
        if ($r -eq $null) { continue }
        $a = $r.Width * $r.Height
        if ($a -gt $bestArea) { $bestArea = $a; $best = $e }
    }
    return $best
}
function Get-AccState([object]$acc, $child) {
    try { return [int]$acc.get_accState($child) } catch { }
    try { return [int]$acc.accState($child) } catch { }
    return -1
}
function Get-AccName([object]$acc, $child) {
    try { $r = [string]$acc.get_accName($child); if ($r -ne '') { return $r } } catch { }
    try { $r = [string]$acc.accName($child); if ($r -ne '') { return $r } } catch { }
    try { $r = [string]$acc.accName(); if ($r -ne '') { return $r } } catch { }
    return ''
}
function Dump-Msaa([IntPtr]$h, [string]$label) {
    $o = [DUMP.U]::Msaa($h)
    if ($o -eq $null) { Emit ("MSAA {0} obj=null" -f $label); return }
    $cnt = 0
    try { $cnt = [int]$o.accChildCount } catch { }
    Emit ("MSAA {0} children={1}" -f $label, $cnt)
    for ($i = 1; $i -le $cnt -and $i -le 40; $i++) {
        $nm = Get-AccName $o $i
        $st = Get-AccState $o $i
        $sel = 0
        if (($st -band 0x2) -ne 0) { $sel = 1 }
        Emit ("MSAA-ITEM {0} idx={1} name='{2}' sel={3}" -f $label, $i, (Esc $nm), $sel)
    }
}

$proc = $null
if ($TargetPid -gt 0) { $proc = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue }
else { $proc = Get-Process -Name $ProcessName -ErrorAction SilentlyContinue | Sort-Object StartTime -Descending | Select-Object -First 1 }
if ($proc -eq $null) {
    Emit "DUMP result=no-process process=$ProcessName scope=$Scope"
    exit 0
}
Emit ("DUMP scope=$Scope pid={0}" -f $proc.Id)

if ($Scope -eq 'toolbar') {
    $main = Get-MainWindow $proc.Id
    if ($main -eq $null) { Emit 'DUMP result=no-main-window'; exit 0 }
    $aidCond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty, 'ButtonPrintDocument')
    $anchor = $main.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $aidCond)
    if ($anchor -eq $null) { Emit 'ANCHOR aid=ButtonPrintDocument found=0' }
    else { Emit ('ANCHOR aid=ButtonPrintDocument found=1 rect={0}' -f (Get-UiaRect $anchor)) }
    $btnCond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Button)
    $btns = $main.FindAll([System.Windows.Automation.TreeScope]::Descendants, $btnCond)
    Emit ("BTNS count={0}" -f $btns.Count)
    for ($i = 0; $i -lt $btns.Count; $i++) {
        $e = $btns.Item($i)
        Emit ("BTN name='{0}' aid='{1}' rect={2} en={3}" -f (Get-UiaName $e), (Get-UiaAid $e), (Get-UiaRect $e), (Get-UiaEnabled $e))
    }
    $tabCond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::TabItem)
    $tabs = $main.FindAll([System.Windows.Automation.TreeScope]::Descendants, $tabCond)
    Emit ("TABS count={0}" -f $tabs.Count)
    for ($i = 0; $i -lt $tabs.Count; $i++) {
        $e = $tabs.Item($i)
        Emit ("TAB name='{0}' aid='{1}' rect={2} en={3}" -f (Get-UiaName $e), (Get-UiaAid $e), (Get-UiaRect $e), (Get-UiaEnabled $e))
    }
    Emit 'DUMP result=toolbar-done'
    exit 0
}

# scope = printdialog
$tops = [DUMP.U]::Tops()
$dialog = [IntPtr]::Zero
foreach ($h in $tops) {
    if ([DUMP.U]::IsWindowVisible($h) -and (Get-Cls $h) -eq '#32770') { $dialog = $h; break }
}
if ($dialog -eq [IntPtr]::Zero) {
    Emit 'DUMP result=no-32770-dialog visible-tops:'
    foreach ($h in $tops) {
        if ([DUMP.U]::IsWindowVisible($h)) {
            Emit ("TOP class='{0}' title='{1}' rect={2}" -f (Esc (Get-Cls $h)), (Esc (Get-Txt $h)), (Get-HwndRect $h))
        }
    }
    exit 0
}
Emit ('DLG class={0} title="{1}" rect={2}' -f (Esc (Get-Cls $dialog)), (Esc (Get-Txt $dialog)), (Get-HwndRect $dialog))
Emit ('DEFPRINTER name="{0}"' -f (Get-DefaultPrinter))

# child controls (id / class / text / rect / visible)
$kids = [DUMP.U]::Kids($dialog)
Emit ("KIDS count={0}" -f $kids.Count)
foreach ($k in $kids) {
    $cls = Get-Cls $k
    $vis = '0'
    if ([DUMP.U]::IsWindowVisible($k)) { $vis = '1' }
    $id = [DUMP.U]::GetDlgCtrlID($k)
    Emit ("KID id={0} class='{1}' text='{2}' rect={3} vis={4}" -f $id, (Esc $cls), (Esc (Get-Txt $k)), (Get-HwndRect $k), $vis)
    if ($cls -match 'List|Combo|DirectUI') { Dump-Msaa $k ('cls=' + $cls + ' id=' + $id) }
}

# UIA ListItems inside the dialog (name + chosen state) -- read-only
try {
    $dlgEl = [System.Windows.Automation.AutomationElement]::FromHandle($dialog)
    $liCond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::ListItem)
    $items = $dlgEl.FindAll([System.Windows.Automation.TreeScope]::Descendants, $liCond)
    Emit ("UIALIST count={0}" -f $items.Count)
    for ($i = 0; $i -lt $items.Count; $i++) {
        $e = $items.Item($i)
        $sel = 'na'
        try {
            $p = $e.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern)
            if ($p.Current.IsSelected) { $sel = '1' } else { $sel = '0' }
        } catch { }
        Emit ("UIALIST-ITEM idx={0} name='{1}' sel={2}" -f $i, (Get-UiaName $e), $sel)
    }
} catch { }
# UIA edits and combos inside the dialog (read-only): aid, name, current value
# -- the save dialog's filename field lives in one of these, and which fill
# leg renders is decided from this dump, not guessed.
try {
    $dlgEl2 = [System.Windows.Automation.AutomationElement]::FromHandle($dialog)
    $edCond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Edit)
    $edits = $dlgEl2.FindAll([System.Windows.Automation.TreeScope]::Descendants, $edCond)
    Emit ("UIAEDITS count={0}" -f $edits.Count)
    for ($i = 0; $i -lt $edits.Count; $i++) {
        $e = $edits.Item($i)
        $val = 'na'
        try { $vp2 = $e.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern); $val = [string]$vp2.Current.Value } catch { }
        Emit ("UIAEDIT idx={0} aid='{1}' name='{2}' value='{3}' rect={4}" -f $i, (Get-UiaAid $e), (Get-UiaName $e), (Esc $val), (Get-UiaRect $e))
    }
    $cbCond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::ComboBox)
    $cbos = $dlgEl2.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cbCond)
    Emit ("UIACOMBOS count={0}" -f $cbos.Count)
    for ($i = 0; $i -lt $cbos.Count; $i++) {
        $e = $cbos.Item($i)
        $val = 'na'
        try { $vp3 = $e.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern); $val = [string]$vp3.Current.Value } catch { }
        Emit ("UIACOMBO idx={0} aid='{1}' name='{2}' value='{3}' rect={4}" -f $i, (Get-UiaAid $e), (Get-UiaName $e), (Esc $val), (Get-UiaRect $e))
    }
} catch { }
Emit 'DUMP result=printdialog-done'
exit 0
