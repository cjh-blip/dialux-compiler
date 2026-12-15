# -*- coding: utf-8 -*-
"""3D 家具 UIA 三级降级（B 内置库 -> A .3ds 导入 -> Cuboid 兜底）与纯 ASCII 契约测试。"""
from __future__ import annotations

import base64
import importlib.util
import subprocess
from pathlib import Path

from src.core.env import NO_WINDOW
from src.executor.uia.furniture import (
    FURNITURE_PS1,
    build_furniture_command,
    extract_tier_receipt,
    place_furniture,
    place_furniture_batch,
    resolve_fallback_chain,
)

REPO = Path(__file__).resolve().parent.parent


def _load_real_action():
    spec = importlib.util.spec_from_file_location("real_action_t2", REPO / "scripts" / "real_action.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sample_3tier_item(
    item_id: str = "DESK-1",
    *,
    tier: str = "B",
    fallback_chain: list[str] | None = None,
    with_catalog: bool = True,
    model_3ds_path: str | None = r"D:\models\desk_200x100.3ds",
) -> dict:
    rec: dict = {
        "id": item_id,
        "room_id": "ROOM-1",
        "bbox": [3.785, 5.5, 5.785, 6.5],
        "width_m": 2.0,
        "length_m": 1.0,
        "height_m": 0.75,
        "tier": tier,
        "center_m": [4.785, 6.0, 0.0],
        "rotation_z_deg": 90.0,
        "target_dims_m": [2.0, 1.0, 0.75],
    }
    if fallback_chain is not None:
        rec["fallback_chain"] = list(fallback_chain)
    if with_catalog:
        rec["catalog_entry"] = {
            "ui_category": "办公家具",
            "ui_name": "200x100 会议桌",
            "search_query": "会议桌",
            "csv_category": "Moebel",
            "csv_subcategory": "Tische",
            "file": "200x100_desk.m3d",
            "dims_m": [2.0, 1.0, 0.715],
        }
    if model_3ds_path is not None:
        rec["model_3ds_path"] = model_3ds_path
    return rec


def _flag_value(cmd: list[str], flag: str) -> str:
    idx = cmd.index(flag)
    return cmd[idx + 1]


def test_furniture_ps1_is_strictly_pure_ascii_and_has_measured_uia_chain():
    """furniture.ps1 每字节必须 < 128，并包含全部实测 UIA 链、焦点踢出与 .3ds 导入分支。"""
    raw = FURNITURE_PS1.read_bytes()
    bad = [(i, b) for i, b in enumerate(raw) if b >= 128]
    assert not bad, f"furniture.ps1 含 {len(bad)} 个非 ASCII 字节，首个偏移 {bad[0][0]}"

    src = raw.decode("ascii")
    # 实测 B 链 + 中文标签 Unicode 码点
    for tok in (
        "FurnitureCatalog",
        "PART_TextBox",
        "_listSelection",
        "_lbl",
        "aid_DrawPoint",
        "_renderHost",
        "PositionVectorControl_X",
        "PositionVectorControl_Y",
        "PositionVectorControl_Z",
        "RotationVectorControl_Z",
        "SizeVectorControl_X",
        "Set-FieldWithKick",
        ".SetFocus()",
        "0x66F4", "0x591A", "0x7269", "0x4EF6",  # 更多物件
        "0x5BF9", "0x8C61", "0x76EE", "0x5F55",  # 对象目录
        "0x5957", "0x7528",                      # 套用
        "0x5BFC", "0x5165",                      # 导入
        "0x7ACB", "0x65B9", "0x4F53",            # 立方体
        # A 链 (.3ds 导入 + Win11 文件对话框)
        "import_3ds",
        "FurnitureImport",
        "Find-FileDialog",
        "Cancel-FileDialogs",
        "SendMessageTimeoutStr",
        "0x000C",
        "0x00F5",
        # TargetPid & Save 保留
        "[int]$TargetPid = 0",
        "[switch]$NoSave",
        "ById 'Save'",
    ):
        assert tok in src, f"furniture.ps1 缺少关键契约标记：{tok}"


def test_resolve_fallback_chain_and_ascii_command_encoding():
    """resolve_fallback_chain 正确按 B -> A -> Cuboid 过滤，且 CLI 参数全纯 ASCII。"""
    legacy = {"id": "t0", "room_id": "r1", "bbox": [0, 0, 1, 1], "height_m": 0.75}
    assert resolve_fallback_chain(legacy) == ["Cuboid"]

    full = _sample_3tier_item(fallback_chain=["B", "A", "Cuboid"])
    assert resolve_fallback_chain(full) == ["B", "A", "Cuboid"]

    b_only = _sample_3tier_item(fallback_chain=["B", "A", "Cuboid"], model_3ds_path=None)
    assert resolve_fallback_chain(b_only) == ["B", "Cuboid"]

    cmd_b = build_furniture_command(full, tier="B", target_pid=8888, save=False)
    assert all(arg.isascii() for arg in cmd_b), "传给 PowerShell 5.1 的 CLI 参数必须全 ASCII"
    assert _flag_value(cmd_b, "-Mode") == "catalog"
    assert _flag_value(cmd_b, "-TargetPid") == "8888"
    assert "-NoSave" in cmd_b
    assert base64.b64decode(_flag_value(cmd_b, "-CatalogCategoryB64")).decode("utf-8") == "办公家具"
    assert base64.b64decode(_flag_value(cmd_b, "-CatalogItemB64")).decode("utf-8") == "200x100 会议桌"
    assert base64.b64decode(_flag_value(cmd_b, "-CatalogSearchB64")).decode("utf-8") == "会议桌"
    assert _flag_value(cmd_b, "-RotationZ") == "90.0"
    assert "-ApplySizeOverride" in cmd_b


def test_place_furniture_tier_b_hit_without_fallback(monkeypatch):
    """Tier B 一次命中时不再尝试 A 或 Cuboid，且正确回报 hit_tier=B。"""
    calls: list[list[str]] = []

    class _Proc:
        def __init__(self, cmd):
            calls.append(list(cmd))
            self.stdout = iter([
                "STEP furniture-tool ok pid=4321 mode=catalog\n",
                "STEP furniture-catalog ok tier=B\n",
                "STEP furniture-position ok tier=B rot=90\n",
                "STEP furniture-tier ok tier=B\n",
                "STEP furniture-save ok\n",
                "STEP furniture-done ok tier=B\n",
            ])
            self.stderr = None

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr("src.executor.uia.furniture.subprocess.Popen", lambda cmd, **kw: _Proc(cmd))
    item = _sample_3tier_item(fallback_chain=["B", "A", "Cuboid"])
    events = place_furniture(item, target_pid=4321, save=True)
    receipt = extract_tier_receipt(item, events)

    assert len(calls) == 1
    assert _flag_value(calls[0], "-Mode") == "catalog"
    assert _flag_value(calls[0], "-TargetPid") == "4321"
    assert "-NoSave" not in calls[0]
    assert all(e.ok for e in events)
    assert receipt["requested_tier"] == "B"
    assert receipt["hit_tier"] == "B"
    assert receipt["ok"] is True
    assert receipt["tier_trace"] == [{"tier": "B", "ok": True, "detail": "placed"}]


def test_place_furniture_fallback_b_to_a_to_cuboid(monkeypatch):
    """B 失败 -> 自动尝试 A -> A 失败 -> 自动降级 Cuboid 成功，全程保留 TargetPid 与回执轨迹。"""
    calls: list[list[str]] = []

    class _Proc:
        def __init__(self, cmd):
            calls.append(list(cmd))
            mode = _flag_value(cmd, "-Mode")
            if mode == "catalog":
                self.stdout = iter([
                    "STEP furniture-tool ok pid=7777 mode=catalog\n",
                    "STEP furniture-catalog fail catalog-item-not-found\n",
                ])
                self._rc = 1
            elif mode == "import_3ds":
                self.stdout = iter([
                    "STEP furniture-tool ok pid=7777 mode=import_3ds\n",
                    "STEP furniture-import fail import-file-dialog-stuck\n",
                ])
                self._rc = 1
            else:
                self.stdout = iter([
                    "STEP furniture-tool ok pid=7777 mode=cuboid\n",
                    "STEP furniture-dimensions ok\n",
                    "STEP furniture-position ok tier=Cuboid rot=90\n",
                    "STEP furniture-tier ok tier=Cuboid\n",
                    "STEP furniture-save ok skip=no-save\n",
                    "STEP furniture-done ok tier=Cuboid\n",
                ])
                self._rc = 0
            self.stderr = None

        def wait(self, timeout=None):
            return self._rc

    monkeypatch.setattr("src.executor.uia.furniture.subprocess.Popen", lambda cmd, **kw: _Proc(cmd))
    item = _sample_3tier_item(fallback_chain=["B", "A", "Cuboid"])
    events = place_furniture(item, target_pid=7777, save=False)
    receipt = extract_tier_receipt(item, events)

    assert [_flag_value(c, "-Mode") for c in calls] == ["catalog", "import_3ds", "cuboid"]
    assert all(_flag_value(c, "-TargetPid") == "7777" for c in calls)
    assert all("-NoSave" in c for c in calls)
    assert all(e.ok for e in events)
    assert receipt["ok"] is True
    assert receipt["requested_tier"] == "B"
    assert receipt["hit_tier"] == "Cuboid"
    assert [t["tier"] for t in receipt["tier_trace"]] == ["B", "A", "Cuboid"]
    assert receipt["tier_trace"][0] == {"tier": "B", "ok": False, "detail": "catalog-item-not-found"}
    assert receipt["tier_trace"][1] == {"tier": "A", "ok": False, "detail": "import-file-dialog-stuck"}
    assert receipt["tier_trace"][2]["ok"] is True


def test_place_furniture_fallback_b_to_a_hit(monkeypatch):
    """B 失败 -> 降级 A（.3ds 导入）命中并透传 Model3dsPathB64。"""
    calls: list[list[str]] = []

    class _Proc:
        def __init__(self, cmd):
            calls.append(list(cmd))
            mode = _flag_value(cmd, "-Mode")
            if mode == "catalog":
                self.stdout = iter(["STEP furniture-catalog fail catalog-apply-disabled\n"])
                self._rc = 1
            else:
                self.stdout = iter([
                    "STEP furniture-import ok tier=A\n",
                    "STEP furniture-position ok tier=A rot=90\n",
                    "STEP furniture-tier ok tier=A\n",
                    "STEP furniture-save ok\n",
                    "STEP furniture-done ok tier=A\n",
                ])
                self._rc = 0
            self.stderr = None

        def wait(self, timeout=None):
            return self._rc

    monkeypatch.setattr("src.executor.uia.furniture.subprocess.Popen", lambda cmd, **kw: _Proc(cmd))
    item = _sample_3tier_item(
        fallback_chain=["B", "A", "Cuboid"],
        model_3ds_path=r"D:\模型库\会议桌.3ds",
    )
    events = place_furniture(item, target_pid=3333, save=True)
    receipt = extract_tier_receipt(item, events)

    assert [_flag_value(c, "-Mode") for c in calls] == ["catalog", "import_3ds"]
    decoded_3ds = base64.b64decode(_flag_value(calls[1], "-Model3dsPathB64")).decode("utf-8")
    assert decoded_3ds == r"D:\模型库\会议桌.3ds"
    assert "-Model3dsPath" not in calls[1], "含中文路径只走 Base64，避免 PS 5.1 命令行编码损坏"
    assert receipt["ok"] is True
    assert receipt["requested_tier"] == "B"
    assert receipt["hit_tier"] == "A"


def test_place_furniture_batch_saves_only_final_item_and_reports_by_tier(monkeypatch):
    """批量摆放时仅末件保存，且 TargetPid 透传到每一件，按件回报 hit_tier 与 by_tier。"""
    calls: list[list[str]] = []

    class _Proc:
        def __init__(self, cmd):
            calls.append(list(cmd))
            mode = _flag_value(cmd, "-Mode")
            tier = {"catalog": "B", "import_3ds": "A", "cuboid": "Cuboid"}[mode]
            nosave = "-NoSave" in cmd
            save_line = "STEP furniture-save ok skip=no-save\n" if nosave else "STEP furniture-save ok\n"
            self.stdout = iter([
                f"STEP furniture-tier ok tier={tier}\n",
                save_line,
                f"STEP furniture-done ok tier={tier}\n",
            ])
            self.stderr = None

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr("src.executor.uia.furniture.subprocess.Popen", lambda cmd, **kw: _Proc(cmd))
    items = [
        _sample_3tier_item("F-B", tier="B", fallback_chain=["B", "Cuboid"], model_3ds_path=None),
        _sample_3tier_item("F-A", tier="A", fallback_chain=["A", "Cuboid"], with_catalog=False),
        {"id": "F-C", "room_id": "ROOM-1", "bbox": [0, 0, 1, 1], "height_m": 0.75},
    ]

    events, summary = place_furniture_batch(items, target_pid=5555, save=True)
    assert len(calls) == 3
    assert all(_flag_value(c, "-TargetPid") == "5555" for c in calls)
    assert "-NoSave" in calls[0]
    assert "-NoSave" in calls[1]
    assert "-NoSave" not in calls[2], "仅末件必须真正触发 Save"

    assert summary["requested"] == 3
    assert summary["placed"] == 3
    assert summary["failed"] == 0
    assert summary["by_tier"] == {"B": 1, "A": 1, "Cuboid": 1}
    assert [r["hit_tier"] for r in summary["items"]] == ["B", "A", "Cuboid"]
    assert all(e.ok for e in events)

    # 通过 real_action._ch_place_furniture 透传 batch items 与单件回执
    ra = _load_real_action()
    calls.clear()
    ok, data, err = ra._ch_place_furniture(
        {"items": items, "target_pid": 6666, "save": True},
        lambda _e: None,
        lambda: False,
    )
    assert ok is True and err == ""
    assert data["by_tier"] == {"B": 1, "A": 1, "Cuboid": 1}
    assert all(_flag_value(c, "-TargetPid") == "6666" for c in calls)
    assert ("-NoSave" in calls[0]) and ("-NoSave" in calls[1]) and ("-NoSave" not in calls[2])

    # 单件调用返回 requested_tier / hit_tier / tier_trace
    calls.clear()
    ok1, data1, err1 = ra._ch_place_furniture(
        {"furniture": items[0], "target_pid": 6666, "save": False},
        lambda _e: None,
        lambda: False,
    )
    assert ok1 is True and err1 == ""
    assert data1["item_id"] == "F-B"
    assert data1["requested_tier"] == "B"
    assert data1["hit_tier"] == "B"
    assert data1["save"] is False


def test_place_furniture_cancel_stops_fallback_immediately(monkeypatch):
    """用户取消时立即停止，不再尝试后续降级层级。"""
    calls: list[list[str]] = []

    class _Proc:
        def __init__(self, cmd):
            calls.append(list(cmd))
            self.stdout = iter(["STEP furniture-tool ok pid=1 mode=catalog\n"])
            self.stderr = None
            self.killed = False

        def kill(self):
            self.killed = True

        def wait(self, timeout=None):
            return -1

    monkeypatch.setattr("src.executor.uia.furniture.subprocess.Popen", lambda cmd, **kw: _Proc(cmd))
    item = _sample_3tier_item(fallback_chain=["B", "A", "Cuboid"])
    events = place_furniture(item, target_pid=1, cancel_check=lambda: True)
    assert len(calls) == 1
    assert events[-1].name == "cancelled" and events[-1].ok is False


def test_furniture_ps1_ps51_parse_and_clean_same_num_runtime():
    """真实 PowerShell 5.1 解析 furniture.ps1 零语法错，且抽取 Fmt/CleanNumStr/SameNum 实跑数值比较全过。"""
    ps_path = str(FURNITURE_PS1).replace("'", "''")
    script = f"""
$ErrorActionPreference = 'Stop'
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile('{ps_path}', [ref]$tokens, [ref]$errors)
if ($errors.Count -gt 0) {{
    throw ("PARSE_ERRORS=" + ($errors | ForEach-Object {{ $_.ToString() }}) -join '; ')
}}
$script:Inv = [System.Globalization.CultureInfo]::InvariantCulture
$funcs = $ast.FindAll({{ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }}, $false)
foreach ($f in $funcs) {{
    if ($f.Name -in @('Fmt', 'CleanNumStr', 'SameNum')) {{
        Invoke-Expression $f.Extent.Text
    }}
}}
$checks = @(
    @('1.400', '1.4', $false, $true),
    @('1.400 m', '1.4', $false, $true),
    @('0.720', '0.72', $false, $true),
    @('4.780', '4.78', $false, $true),
    @('0.000', '0', $false, $true),
    @("$([char]0x2212)0.500 m", '-0.5', $false, $true),
    @("90.0$([char]0x00B0)", '90', $true, $true),
    @('-90.0', '270', $true, $true),
    @('1.400', '1.5', $false, $false)
)
foreach ($c in $checks) {{
    $got = SameNum $c[0] $c[1] -Angle:$c[2]
    if ($got -ne $c[3]) {{
        throw ("MISMATCH: a=$($c[0]) b=$($c[1]) angle=$($c[2]) want=$($c[3]) got=$got")
    }}
}}
Write-Output ("PS51_OK count=" + $checks.Count)
"""
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        **NO_WINDOW,
    )
    assert proc.returncode == 0, f"PS 5.1 校验失败：stdout={proc.stdout!r} stderr={proc.stderr!r}"
    assert "PS51_OK count=9" in proc.stdout


def test_real_action_place_furniture_failure_includes_fallback_trace(monkeypatch):
    """全层级失败时，_ch_place_furniture 错误信息保留末层前缀并附带降级轨迹。"""
    class _Proc:
        def __init__(self, cmd):
            mode = _flag_value(cmd, "-Mode")
            if mode == "catalog":
                self.stdout = iter([
                    "STEP furniture-tool ok pid=1 mode=catalog\n",
                    "STEP furniture-position fail position-set-unconfirmed tier=B PositionVectorControl_X(want=1.4,got=1.400)\n",
                ])
            elif mode == "import_3ds":
                self.stdout = iter([
                    "STEP furniture-tool ok pid=1 mode=import_3ds\n",
                    "STEP furniture-import fail import-file-dialog-stuck\n",
                ])
            else:
                self.stdout = iter([
                    "STEP furniture-tool ok pid=1 mode=cuboid\n",
                    "STEP furniture-dimensions fail cuboid-dimension-set-failed CuboidWidth(want=1.4,got=1.400)\n",
                ])
            self.stderr = None

        def wait(self, timeout=None):
            return 1

    monkeypatch.setattr("src.executor.uia.furniture.subprocess.Popen", lambda cmd, **kw: _Proc(cmd))
    ra = _load_real_action()
    item = _sample_3tier_item(fallback_chain=["B", "A", "Cuboid"])
    ok, data, err = ra._ch_place_furniture(
        {"furniture": item, "target_pid": 1, "save": False},
        lambda _e: None,
        lambda: False,
    )
    assert ok is False
    assert err.startswith("写入家具尺寸：cuboid-dimension-set-failed")
    assert "降级轨迹：" in err
    assert "B:position-set-unconfirmed" in err
    assert "A:import-file-dialog-stuck" in err
    assert "Cuboid:cuboid-dimension-set-failed" in err
    assert len(data["tier_trace"]) == 3


def test_build_furniture_command_placement_pos_and_cuboid_rotation_isolation():
    """Tier B 优先使用 placement_pos_m；Cuboid 始终用 center_m 且不继承 Tier B 朝向角，ps1 按 Size->Rot->Pos 写入。"""
    item = _sample_3tier_item("CAB-1", tier="B", fallback_chain=["B", "Cuboid"])
    item["center_m"] = [11.675, 4.78, 0.0]
    item["placement_pos_m"] = [11.9, 5.28, 0.0]
    item["rotation_z_deg"] = 270.0

    cmd_b = build_furniture_command(item, tier="B", target_pid=1)
    assert _flag_value(cmd_b, "-CenterX") == "11.9"
    assert _flag_value(cmd_b, "-CenterY") == "5.28"
    assert _flag_value(cmd_b, "-RotationZ") == "270.0"

    cmd_c = build_furniture_command(item, tier="Cuboid", target_pid=1)
    assert _flag_value(cmd_c, "-CenterX") == "11.675"
    assert _flag_value(cmd_c, "-CenterY") == "4.78"
    assert "-RotationZ" not in cmd_c

    ps_src = FURNITURE_PS1.read_text(encoding="ascii")
    idx_size = ps_src.index("SizeVectorControl_X")
    idx_rot = ps_src.index("RotationVectorControl_Z")
    idx_pos = ps_src.index("Set-FieldWithKick 'PositionVectorControl_X'")
    assert idx_size < idx_rot < idx_pos
