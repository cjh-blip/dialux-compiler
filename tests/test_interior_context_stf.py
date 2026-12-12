"""Task 2.4：IR 门窗/分区挂高 Z/表面反射比扩展与免费 STF 导出单元测试。"""
from __future__ import annotations

import json
import re
from pathlib import Path

import jsonschema

from src.exporter.stf import ir_to_stf

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "spec" / "ir.schema.json"


def _two_zone_ir() -> dict:
    return {
        "schema_version": "0.1",
        "project": {"name": "zoned-512", "source": {"dwg": "room.dxf"}, "units": "m"},
        "storeys": [
            {
                "level": 1,
                "spaces": [
                    {
                        "id": "R512",
                        "name": "512会议室",
                        "ceil_h": 3.18,
                        "polygon": [[0, 0], [10, 0], [10, 8], [0, 8], [0, 0]],
                        "openings": [
                            {
                                "name": "西窗1",
                                "kind": "window",
                                "center": [0.0, 4.0],
                                "width_m": 2.4,
                                "height": 1.8,
                                "sill_h": 0.9,
                                "reflectance": 0.04,
                                "opaque": True,
                            },
                            {
                                "name": "北门1",
                                "kind": "door",
                                "center": [5.0, 8.0],
                                "width_m": 1.2,
                                "height": 2.2,
                                "opaque": True,
                            },
                        ],
                        "ceiling_zones": [
                            {
                                "id": "Z_LOW",
                                "name": "周边吊顶低区",
                                "polygon": [[0, 0], [4, 0], [4, 8], [0, 8]],
                                "height_m": 2.76,
                            },
                            {
                                "id": "Z_HIGH",
                                "name": "中心主吊顶",
                                "polygon": [[4, 0], [10, 0], [10, 8], [4, 8]],
                                "height_m": 3.18,
                            },
                        ],
                        "surface_reflectances": {
                            "ceiling": 0.70,
                            "wall": 0.50,
                            "floor": 0.20,
                            "window_no_daylight": 0.04,
                        },
                        "luminaires": [
                            {"symbol": "DL-A", "x": 2.0, "y": 4.0, "z": 3.18, "catalog_match": True},
                            {"symbol": "DL-A", "x": 7.0, "y": 4.0, "z": 2.80, "catalog_match": True},
                            {
                                "symbol": "DL-A",
                                "x": 2.5,
                                "y": 4.0,
                                "z": 2.50,
                                "z_override": True,
                                "catalog_match": True,
                                "rotation": [0.0, 0.0, 90.0],
                            },
                        ],
                    }
                ],
            }
        ],
    }


def test_ir_schema_accepts_interior_context_fields() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.validate(instance=_two_zone_ir(), schema=schema)


def test_stf_emits_zoned_z_rotation_and_reflectances() -> None:
    text = ir_to_stf(_two_zone_ir())
    assert "R_Ceiling=0.7" in text
    assert "R_Wall=0.5" in text
    assert "R_Floor=0.2" in text
    assert "Lum1.Pos=2 4 2.76" in text
    assert "Lum2.Pos=7 4 3.18" in text
    assert "Lum3.Pos=2.5 4 2.5" in text
    assert "Lum3.Rot=0 0 90" in text


def test_legacy_ir_emits_zero_reflectance_lines() -> None:
    legacy = {
        "schema_version": "0.1",
        "project": {"name": "legacy", "source": {}, "units": "m"},
        "storeys": [
            {
                "level": 1,
                "spaces": [
                    {
                        "id": "R1",
                        "name": "R1",
                        "ceil_h": 2.8,
                        "polygon": [[0, 0], [5, 0], [5, 4], [0, 4]],
                        "luminaires": [
                            {"symbol": "C0", "x": 2.5, "y": 2.0, "z": 2.8, "catalog_match": True}
                        ],
                    }
                ],
            }
        ],
    }
    text = ir_to_stf(legacy)
    assert not re.search(r"^R_(Ceiling|Wall|Floor)=", text, flags=re.MULTILINE)
    assert "Lum1.Pos=2.5 2 2.8" in text
    assert "Lum1.Rot=0 0 0" in text
