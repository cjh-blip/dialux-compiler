# -*- coding: utf-8 -*-
"""`evo_inspect` 的契约测试：绝对坐标叠加、网格归属、逐位比对。

用**合成的最小 .evo**（zip + 十几行 ProjectData.dat），不入库真实工程
（208 那份 4.6 MB）。合成样本的好处是每条规则都能单独构造，失败时一眼看出
是哪条规则崩了。

背景：2026-11-25 因为把"局部坐标"当"绝对坐标"，误判成"DIALux 重定位了房间"。
这里把那个坑钉死——排布内的灯具必须叠加排布原点才算绝对位置。
"""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from src.executor.evo_inspect import (
    arrangements,
    inspect_evo,
    luminaires,
    match_positions,
    room_contours,
)

# 房间内轮廓（与 STF 写入值同形制）
ROOM = [(0.0, 0.0), (10.0, 0.0), (10.0, 8.0), (0.0, 8.0)]
OUTER = [(-0.4, -0.4), (10.4, -0.4), (10.4, 8.4), (-0.4, 8.4)]


def _build_evo(tmp_path: Path, *, with_arrangement: bool = True) -> Path:
    """最小可用 .evo：1 个 2x2 网格排布 + 3 盏排布内灯 + 1 盏独立灯。"""
    lines = [
        "#1 = Storey (1, 'aaa', (#2), #3, #4, #5);",
        f"#10 = StoreyContourRepresentationData (#1, 0, (), (), False, "
        f"(1., 1., 1.), ({', '.join(f'({x}, {y})' for x, y in ROOM)}));",
        f"#11 = StoreyContourRepresentationData (#1, 0, (), (), False, "
        f"(1., 1., 1.), ({', '.join(f'({x}, {y})' for x, y in OUTER)}));",
    ]
    if with_arrangement:
        # 2x2 网格，跨度 2x2 → 节点局部坐标 (-1,-1) (1,-1) (-1,1) (1,1)
        lines += [
            "#20 = LuminaireArrangement (9, 'bbb', (#21, #22), #23, #24, $);",
            "#21 = ArrangementPropertySet (10, 'ccc', #20, .Surface., .Ceiling., .Illuminance., 500.);",
            "#22 = CommonInformationPropertySet (11, 'ddd', #20, $, $, $);",
            "#23 = CoordSys3D ((10., 10., 4.), (1., 0., 0.), (0., 1., 0.), (0., 0., 1.));",
            "#24 = InstanceGeometricRepresentation (#20, #25);",
            "#25 = FieldArrangementRepresentationData (#20, 0, (), (), False, (1., 1., 1.), "
            "(0., 0., 0.), (0., 0., 0.), 2, 2, (2., 2.), .Center., .Center., "
            ".ElementCount., .ElementCount., .Center., .Center., (2., 2.), "
            "((-1., -1.), (1., -1.), (1., 1.), (-1., 1.)), False, False, $, $, .None., (), (), ());",
        ]
        # 3 盏落在网格节点上 → 应被判为排布内，绝对 = 局部 + (10,10,4)
        for i, (lx, ly) in enumerate([(-1.0, -1.0), (1.0, -1.0), (1.0, 1.0)]):
            base = 30 + i * 10
            lines += [
                f"#{base} = CoordSys3D (({lx}, {ly}, 0.), (1., 0., 0.), (0., 1., 0.), (0., 0., 1.));",
                f"#{base + 1} = MappedLuminaireGeometricRepresentation (#{base + 5}, #{base + 6});",
                f"#{base + 5} = CommonInformationPropertySet ({base}, 'eee', #{base + 5}, $, $, $);",
                f"#{base + 6} = LuminaireElementRepresentationData (#{base + 5}, 2, (), (), False, (1., 1., 1.));",
                f"#{base + 5} = LuminaireElement (100, 'f{i}', (#{base + 5},), #{base}, "
                f"#{base + 1}, #{base + 1});",
            ]
    # 一盏独立灯：不在任何网格节点上 → 绝对 = 局部
    lines += [
        "#90 = CoordSys3D ((3., 5., 4.), (1., 0., 0.), (0., 1., 0.), (0., 0., 1.));",
        "#91 = MappedLuminaireGeometricRepresentation (#95, #96);",
        "#95 = CommonInformationPropertySet (90, 'ggg', #95, $, $, $);",
        "#96 = LuminaireElementRepresentationData (#95, 2, (), (), False, (1., 1., 1.));",
        "#95 = LuminaireElement (101, 'std', (#95,), #90, #91, #91);",
    ]
    dat = "\r\n".join(lines) + "\r\n"
    out = tmp_path / "synthetic.evo"
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("Project/ProjectData/ProjectData.dat", dat.encode("latin-1"))
    return out


# ------------------------------------------------------------------ 房间轮廓

def test_room_contours_reads_both_polygons(tmp_path) -> None:
    evo = _build_evo(tmp_path)
    cs = room_contours(evo)
    assert len(cs) == 2
    assert sorted(len(c) for c in cs) == [4, 4]


def test_room_contour_coordinates_are_exact(tmp_path) -> None:
    """房间坐标必须逐位读回：STF 写什么，这里就该是什么。"""
    evo = _build_evo(tmp_path)
    inner = min(room_contours(evo), key=lambda c: len(c) if max(p[0] for p in c) < 10.1 else 99)
    xs = sorted({round(p[0], 4) for p in inner})
    assert xs == [0.0, 10.0]


# ------------------------------------------------------------------ 网格排布

def test_arrangement_origin_and_grid(tmp_path) -> None:
    evo = _build_evo(tmp_path)
    (arr,) = arrangements(evo)
    assert arr["origin"]["origin"] == (10.0, 10.0, 4.0)
    assert arr["grid"] == {"cols": 2, "rows": 2, "span_x": 2.0, "span_y": 2.0}


# ------------------------------------------------- 绝对坐标（本轮的核心修复）

def test_arranged_luminaires_add_the_origin(tmp_path) -> None:
    """排布内的灯具必须叠加排布原点，否则会得出"灯都在原点"的假结论。

    局部 (-1,-1,0) + 原点 (10,10,4) = 绝对 (9,9,4)。
    """
    evo = _build_evo(tmp_path)
    rows = luminaires(evo)
    arranged = [r for r in rows if r["arrangement"] is not None]
    assert len(arranged) == 3
    got = {r["absolute"] for r in arranged}
    assert got == {(9.0, 9.0, 4.0), (11.0, 9.0, 4.0), (11.0, 11.0, 4.0)}


def test_local_z_zero_becomes_ceiling_height(tmp_path) -> None:
    """208 的局部 z 是 0，加完原点才是吊顶 4 m——只看局部 z 会以为灯在地面。"""
    evo = _build_evo(tmp_path)
    arranged = [r for r in luminaires(evo) if r["arrangement"] is not None]
    assert all(r["local"][2] == 0.0 for r in arranged)
    assert all(r["absolute"][2] == 4.0 for r in arranged)


def test_standalone_luminaire_is_not_shifted(tmp_path) -> None:
    """独立灯具没有父排布，坐标本身就是绝对位置，不能叠加。"""
    evo = _build_evo(tmp_path)
    standalone = [r for r in luminaires(evo) if r["arrangement"] is None]
    assert len(standalone) == 1
    assert standalone[0]["absolute"] == (3.0, 5.0, 4.0)
    assert standalone[0]["local"] == (3.0, 5.0, 4.0)


def test_without_arrangement_everything_is_absolute(tmp_path) -> None:
    evo = _build_evo(tmp_path, with_arrangement=False)
    assert arrangements(evo) == []
    (row,) = luminaires(evo)
    assert row["absolute"] == (3.0, 5.0, 4.0)


# ------------------------------------------------------------------ 逐位比对

def _rows(points) -> list[dict]:
    return [{"absolute": tuple(p)} for p in points]


def test_match_positions_exact_pass() -> None:
    want = [(1.0, 2.0, 4.0), (3.0, 4.0, 4.0)]
    rep = match_positions(_rows(want), want)
    assert rep["ok"] is True
    assert rep["missing"] == [] and rep["extra"] == []


def test_match_positions_sub_millimetre_is_accepted() -> None:
    """4 位小数容差 = 0.1 mm。浮点噪声放行，但厘米级偏差必须拒绝。"""
    rep = match_positions(_rows([(1.00004, 2.0, 4.0)]), [(1.0, 2.0, 4.0)])
    assert rep["ok"] is True


def test_match_positions_rejects_centimetre_drift() -> None:
    """1 cm 也要报错：落灯的价值就是逐位保真。"""
    rep = match_positions(_rows([(1.01, 2.0, 4.0)]), [(1.0, 2.0, 4.0)])
    assert rep["ok"] is False
    assert rep["missing"][0]["position"] == (1.0, 2.0, 4.0)


def test_match_positions_detects_missing() -> None:
    rep = match_positions(_rows([(1.0, 2.0, 4.0)]),
                          [(1.0, 2.0, 4.0), (5.0, 5.0, 4.0)])
    assert rep["ok"] is False
    assert len(rep["missing"]) == 1
    assert rep["missing"][0]["got"] == 0


def test_match_positions_detects_extra() -> None:
    """多出来的灯同样是错：说明落了图纸上没有的位置。"""
    rep = match_positions(_rows([(1.0, 2.0, 4.0), (9.0, 9.0, 4.0)]),
                          [(1.0, 2.0, 4.0)])
    assert rep["ok"] is False
    assert len(rep["extra"]) == 1


def test_match_positions_multiplicity_for_existing_project() -> None:
    """在已有 28 盏的项目上再落 28 盏：每个位置应有 2 盏。"""
    want = [(1.0, 2.0, 4.0)]
    rep = match_positions(_rows([(1.0, 2.0, 4.0), (1.0, 2.0, 4.0)]), want,
                          multiplicity=2)
    assert rep["ok"] is True
    assert rep["actual_luminaires"] == 2


def test_match_positions_multiplicity_reports_shortfall() -> None:
    want = [(1.0, 2.0, 4.0)]
    rep = match_positions(_rows([(1.0, 2.0, 4.0)]), want, multiplicity=2)
    assert rep["ok"] is False
    assert rep["missing"][0] == {"position": (1.0, 2.0, 4.0), "want": 2, "got": 1}


# ------------------------------------------------------------------ 整体

def test_inspect_evo_bundles_everything(tmp_path) -> None:
    evo = _build_evo(tmp_path)
    info = inspect_evo(evo)
    assert len(info["luminaires"]) == 4
    assert len(info["contours"]) == 2
    assert len(info["arrangements"]) == 1


def test_missing_evo_raises(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        inspect_evo(tmp_path / "nope.evo")
