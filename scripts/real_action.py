#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""真机动作薄 runner（光枢队列 E 阶段1，2026-10-18）。

壳侧（optiflow-app 的 ``core.run_real``）用子进程调本脚本驱动 DIALux。契约：

  stdout 每行一个 JSON 对象——
    {"type":"step","name":…,"title":…,"ok":…,"detail":…,"progress":…}
    {"type":"receipt","ok":bool,"action":…,"data":{…},"err":"人话（失败时非空）"}
  日志一律走 stderr；通道异常收进 ``receipt.err``（类型＋人话），不甩栈。

用法::

    python scripts/real_action.py --list
    python scripts/real_action.py import_stf --params-json '{"stf": "room.stf"}'

纪律：**只加不改**——本文件是新增薄壳；五个通道的既有行为不动，
``on_step`` 是通道侧本轮新增的可选回调（缺省 None 不改行为）。
取消语义：收到 SIGTERM/SIGINT 置位，通道的 ``cancel_check`` 每读一行检查——
停在步与步之间，DIALux 里是半成品（界面必须如实提示，不假装干净退出）。
"""
from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Tuple

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

_CANCELLED = False

Channel = Callable[[Dict[str, Any], Callable[[Any], None], Callable[[], bool]],
                   Tuple[bool, Dict[str, Any], str]]


# ------------------------------------------------------------------ 内部
def _mark_cancel(_sig: Any = None, _frame: Any = None) -> None:
    global _CANCELLED
    _CANCELLED = True


def _cancelled() -> bool:
    return _CANCELLED


def _emit(event: Any) -> None:
    """StepEvent → stdout JSONL 行（壳侧逐行消费做进度）。"""
    print(json.dumps({
        "type": "step",
        "name": event.name,
        "title": event.title,
        "ok": bool(event.ok),
        "detail": event.detail or "",
        "progress": round(float(event.progress or 0.0), 1),
    }, ensure_ascii=False), flush=True)


def _events_err(events: Any) -> str:
    """事件表 → 人话失败原因（取最后一步，不编数）。"""
    if not events:
        return "通道无事件（没跑起来）"
    last = events[-1]
    return f"{last.title}：{last.detail or '失败'}"


def _ev_ok(events: Any) -> bool:
    return bool(events) and all(getattr(e, "ok", False) for e in events)


# ------------------------------------------------------------------ 五通道
def _ch_import_stf(params: Dict[str, Any], emit: Any, cancel: Any) -> Tuple[bool, Dict[str, Any], str]:
    from src.executor.uia.driver import run_import, succeeded

    stf = params.get("stf")
    if not stf:
        raise ValueError("缺参数 stf（STF 文件路径）")
    events = run_import(stf, on_step=emit, cancel_check=cancel,
                        target_pid=int(params.get("target_pid") or 0))
    ok = succeeded(events)
    return ok, {"steps": len(events), "stf": str(stf)}, "" if ok else _events_err(events)


def _ch_place_luminaires(params: Dict[str, Any], emit: Any, cancel: Any) -> Tuple[bool, Dict[str, Any], str]:
    from src.executor.uia.luminaire import place_luminaires

    ies = params.get("ies")
    if not ies:
        raise ValueError("缺参数 ies（合规会员厂商 IES/LDT/GLDF 文件路径）")
    events = place_luminaires(
        ies,
        prototype_name=str(params.get("prototype_name") or ""),
        count_x=int(params.get("count_x") or 0),
        count_y=int(params.get("count_y") or 0),
        cancel_check=cancel,
        on_step=emit,
    )
    ok = _ev_ok(events)
    return ok, {"steps": len(events), "ies": str(ies)}, "" if ok else _events_err(events)


def _ch_replace_luminaires(params: Dict[str, Any], emit: Any, cancel: Any) -> Tuple[bool, Dict[str, Any], str]:
    from src.executor.uia.luminaire import replace_luminaires

    # ies 可空（2026-11-25）：空＝目标型号已在工程灯具目录里，只做类型替换、不导入。
    # 这时必须给 prototype_name，否则「换成什么」无从得知（Python 侧会报人话）。
    ies = params.get("ies") or None
    prototype_name = str(params.get("prototype_name") or "")
    if not ies and not prototype_name:
        raise ValueError(
            "缺参数 ies（新灯具 IES/LDT/GLDF 路径）；"
            "或给 prototype_name 指定工程灯具目录里已有的目标型号")
    scope = str(params.get("scope") or "all")
    events = replace_luminaires(
        ies,
        source_prototype=str(params.get("source_prototype") or ""),
        prototype_name=prototype_name,
        source_count=int(params.get("source_count") or 0),
        source_ordinal=int(params.get("source_ordinal") or 0),
        assume_selected=bool(params.get("assume_selected")),
        scope=scope,
        cancel_check=cancel,
        on_step=emit,
    )
    ok = _ev_ok(events)
    data = {"steps": len(events), "ies": (str(ies) if ies else ""), "scope": scope,
            "source_prototype": str(params.get("source_prototype") or ""),
            "prototype_name": prototype_name}
    return ok, data, "" if ok else _events_err(events)


def _ch_import_luminaire(params: Dict[str, Any], emit: Any,
                         cancel: Any) -> Tuple[bool, Dict[str, Any], str]:
    """只把型号导入工程灯具目录，不排布、不保存。

    供"按图纸坐标落灯"前置使用：坐标落灯是从目录里挑已有原型，
    型号必须先入目录。place 会连自动排布一起做，replace 只换已有灯具。
    """
    from src.executor.uia.luminaire import import_luminaire, import_succeeded

    ies = params.get("ies")
    if not ies:
        raise ValueError("缺参数 ies（要导入的 IES/LDT/GLDF 文件路径）")
    events = import_luminaire(ies, target_pid=int(params.get("target_pid") or 0),
                              cancel_check=cancel, on_step=emit)
    ok = import_succeeded(events)
    # verified 恒为 False：DIALux 不回报导入是否被接受（2026-11-26 实测，
    # 见 docs/ 与 luminaire.py 的 import_succeeded 注释）。调用方要用"能不能
    # 选中这个型号"来判，而不是信这一步的回执。
    data = {"steps": len(events), "ies": str(ies),
            "prototype": Path(str(ies)).stem, "verified": False,
            "note": "导入流程已走完，但 evo 不回报是否接受；以能否选中该型号为准"}
    return ok, data, "" if ok else _events_err(events)


def _ch_place_luminaire_at(params: Dict[str, Any], emit: Any,
                           cancel: Any) -> Tuple[bool, Dict[str, Any], str]:
    """按显式坐标逐盏落灯（不排队列、不靠自动排布）。

    给了 ``evo`` 就按坐标去重：工程里已有的灯先抵掉，只补缺的。
    这不是"可选优化"——落灯是**加法**，不清场，重跑一次就多一套灯
    （run-7cc4c7f161 的 56 盏 = 28 原有 + 28 又落一遍）。
    """
    from src.executor.uia.place_at import place_luminaires_at, place_at_succeeded

    placements = params.get("placements")
    if not isinstance(placements, list) or not placements:
        raise ValueError(
            "缺参数 placements（落灯清单，每条 {x,y,z[,rot_z,prototype]}，单位米/度）")
    save = params.get("save")
    evo = str(params.get("evo") or "").strip() or None
    events = place_luminaires_at(
        placements,
        evo=evo,
        skip_existing=bool(evo),
        save=True if save is None else bool(save),
        target_pid=int(params.get("target_pid") or 0),
        cancel_check=cancel,
        on_step=emit,
    )
    ok = place_at_succeeded(events)
    units = [e for e in events if e.name[:1] == "p" and e.name[1:].isdigit()]
    already = sum(1 for e in events
                  if e.name[:1] == "x" and e.name[1:].isdigit())
    data = {
        "steps": len(events),
        "requested": len(placements),
        "placed": sum(1 for e in units if e.ok),
        "failed": sum(1 for e in units if not e.ok),
        "already": already,
        "deduped": bool(evo),
        "save": True if save is None else bool(save),
    }
    return ok, data, "" if ok else _events_err(events)


def _ch_calc_surfaces(params: Dict[str, Any], emit: Any,
                      cancel: Any) -> Tuple[bool, Dict[str, Any], str]:
    """每桌一个计算面：IR 家具 bbox → 计算面（位置/尺寸/0.75 m/水平）。

    两条输入二选一：
      * ``furniture``：IR 家具记录清单，本通道按 bbox 换算（推荐，来源可追溯）；
      * ``surfaces``：已经算好的面清单，原样使用。

    ``exclude_ids`` 是「哪几件不算桌子」的口径（LINEARC 短号或完整 id），权威在
    平台仓 `plan_summary.EXCLUDED_LINEARC`；这里只执行，不自立判断。
    """
    from src.executor.uia.calc_surface import (
        build_surface_plan, calc_surfaces_succeeded, create_calc_surfaces,
    )

    surfaces = params.get("surfaces")
    furniture = params.get("furniture")
    skipped: list = []
    if surfaces is None:
        if not isinstance(furniture, list) or not furniture:
            raise ValueError(
                "缺参数：要么给 furniture（IR 家具记录清单），要么给 surfaces（面清单）")
        exclude = params.get("exclude_ids") or []
        if isinstance(exclude, dict):
            # {id: 理由}：理由要能说清「柜/架」「白板」这种产品差异，
            # 只写 excluded 分不出「不适用桌面照度」和「根本不是桌面」。
            exclude_ids = list(exclude.keys())
            exclude_reasons = {str(k): str(v) for k, v in exclude.items()}
        elif isinstance(exclude, (list, tuple, set)):
            exclude_ids = list(exclude)
            exclude_reasons = {}
        else:
            raise ValueError("exclude_ids 必须是清单（短号/完整 id）或 {id: 理由} 对象")
        z = params.get("workplane_m")
        surfaces, skipped = build_surface_plan(
            furniture, exclude_ids=exclude_ids, exclude_reasons=exclude_reasons,
            z=float(z) if z not in (None, "") else None)
    if not isinstance(surfaces, list) or not surfaces:
        raise ValueError("换算后一个计算面都没有：检查 bbox / exclude_ids")

    save = params.get("save")
    events = create_calc_surfaces(
        surfaces,
        save=True if save is None else bool(save),
        target_pid=int(params.get("target_pid") or 0),
        cancel_check=cancel,
        on_step=emit,
    )
    ok = calc_surfaces_succeeded(events)
    units = [e for e in events if e.name[:1] == "c" and e.name[1:].isdigit()]
    data = {
        "steps": len(events),
        "requested": len(surfaces),
        "created": sum(1 for e in units if e.ok),
        "failed": sum(1 for e in units if not e.ok),
        "skipped": skipped,
        # 薄板（如 7 cm 宽的屏风）照建照算，但打标：下游据此决定是否计入「桌面达标」。
        # 图纸上有的东西不因为「窄」被删掉——2026-12-07 用户点名 039 后的口径。
        "thin": [s.get("name") for s in surfaces if s.get("thin")],
        "save": True if save is None else bool(save),
        "surfaces": [{"name": s.get("name"), "x": s.get("x"), "y": s.get("y"),
                      "z": s.get("z"), "sx": s.get("sx"), "sy": s.get("sy"),
                      "thin": bool(s.get("thin"))}
                     for s in surfaces],
    }
    return ok, data, "" if ok else _events_err(events)


def _ch_calc_points(params: Dict[str, Any], emit: Any,
                    cancel: Any) -> Tuple[bool, Dict[str, Any], str]:
    """小桌面放计算点：IR 家具多边形/bbox → 计算点（只判该点照度，不判 U₀）。

    两条输入二选一：
      * ``furniture``：IR 家具记录清单（推荐，来源可追溯）；
      * ``points``：已经算好的点清单，原样使用。

    ``exclude_ids`` 与 calc_surfaces 同一口径（权威在平台仓），这里只执行。
    """
    from src.executor.uia.calc_point import (
        build_point_plan, calc_points_receipt, calc_points_succeeded,
        create_calc_points,
    )

    points = params.get("points")
    furniture = params.get("furniture")
    skipped: list = []
    if points is None:
        if not isinstance(furniture, list) or not furniture:
            raise ValueError(
                "缺参数：要么给 furniture（IR 家具记录清单），要么给 points（点清单）")
        exclude = params.get("exclude_ids") or []
        if isinstance(exclude, dict):
            exclude_ids = list(exclude.keys())
            exclude_reasons = {str(k): str(v) for k, v in exclude.items()}
        elif isinstance(exclude, (list, tuple, set)):
            exclude_ids = list(exclude)
            exclude_reasons = {}
        else:
            raise ValueError("exclude_ids 必须是清单（短号/完整 id）或 {id: 理由} 对象")
        z = params.get("workplane_m")
        points, skipped = build_point_plan(
            furniture, exclude_ids=exclude_ids, exclude_reasons=exclude_reasons,
            z=float(z) if z not in (None, "") else None)
    if not isinstance(points, list) or not points:
        raise ValueError("换算后一个计算点都没有：检查 polygon / bbox / exclude_ids")

    save = params.get("save")
    # 去重默认关闭：结果面板只在本次会话算过之后才有点名行，重开工程看到的是空面板，
    # 所以「看不到」必须由调用方显式表达（dedupe + allow_empty_panel），不能默认猜。
    dedupe = bool(params.get("dedupe"))
    allow_empty_panel = bool(params.get("allow_empty_panel"))
    events = create_calc_points(
        points,
        save=True if save is None else bool(save),
        target_pid=int(params.get("target_pid") or 0),
        dedupe=dedupe,
        allow_empty_panel=allow_empty_panel,
        cancel_check=cancel,
        on_step=emit,
    )
    ok = calc_points_succeeded(events)
    units = [e for e in events if e.name[:1] == "p" and e.name[1:].isdigit()]
    data = {
        "steps": len(events),
        "requested": len(points),
        "created": sum(1 for e in units if e.ok),
        "failed": sum(1 for e in units if not e.ok),
        "skipped": skipped,
        # 点只出「该点照度」，不出均匀度：口径见 docs/calc_point_automation_20261208.md
        "judged": "illuminance_at_point",
        "uniformity": False,
        "save": True if save is None else bool(save),
        "points": [{"name": p.get("name"), "x": p.get("x"), "y": p.get("y"),
                    "z": p.get("z"), "point_source": p.get("point_source")}
                   for p in points],
    }
    # 去重口径（already / deduped / existing_names）只由步骤流算；
    # created / failed 与上面的 units 计数同值，不会被改成别的口径。
    data.update(calc_points_receipt(events))
    return ok, data, "" if ok else _events_err(events)


def _ch_place_furniture(params: Dict[str, Any], emit: Any, cancel: Any) -> Tuple[bool, Dict[str, Any], str]:
    from src.executor.uia.furniture import (
        extract_tier_receipt,
        place_furniture,
        place_furniture_batch,
    )

    target_pid = int(params.get("target_pid") or 0)
    save = True if params.get("save") is None else bool(params.get("save"))

    items = params.get("items")
    if items is None and isinstance(params.get("plan"), list):
        items = params.get("plan")
    furniture = params.get("furniture")

    if furniture is None and isinstance(items, list):
        if not items:
            raise ValueError("参数 items 不能为空（每条为含 id/bbox/height_m 的家具记录对象）")
        events, summary = place_furniture_batch(
            items,
            target_pid=target_pid,
            save=save,
            cancel_check=cancel,
            on_step=emit,
        )
        ok = (summary["failed"] == 0 and summary["placed"] == summary["requested"])
        err = "" if ok else _events_err(events)
        return ok, summary, err

    if not isinstance(furniture, dict):
        raise ValueError("缺参数 furniture（IR 家具记录对象，含 id/bbox/height_m）或 items（家具清单）")
    events = place_furniture(
        furniture,
        target_pid=target_pid,
        save=save,
        cancel_check=cancel,
        on_step=emit,
    )
    ok = _ev_ok(events)
    tier_rec = extract_tier_receipt(furniture, events)
    data = {
        "steps": len(events),
        "save": save,
        "item_id": tier_rec["item_id"],
        "requested_tier": tier_rec["requested_tier"],
        "hit_tier": tier_rec["hit_tier"],
        "fallback_chain": tier_rec["fallback_chain"],
        "tier_trace": tier_rec["tier_trace"],
    }
    err = ""
    if not ok:
        err = _events_err(events)
        trace = tier_rec.get("tier_trace") or []
        if len(trace) > 1:
            trace_str = " -> ".join(
                f"{t.get('tier', '?')}:{t.get('detail') or ('ok' if t.get('ok') else 'failed')}"
                for t in trace
            )
            err = f"{err}（降级轨迹：{trace_str}）"
    return ok, data, err


def _ch_ugr(params: Dict[str, Any], emit: Any, cancel: Any) -> Tuple[bool, Dict[str, Any], str]:
    from src.executor.uia.ugr import measure_ugr

    point = params.get("point")
    if point is not None:
        if not (isinstance(point, (list, tuple)) and len(point) == 3):
            raise ValueError("参数 point 必须是 [x, y, z] 或空（空＝复用工程计算点）")
        point = tuple(float(v) for v in point)
    ids = params.get("ids") or {}
    if not isinstance(ids, dict):
        raise ValueError("参数 ids 必须是对象（控件 id 逃生舱，可空）")
    result = measure_ugr(
        point=point,
        step_deg=float(params.get("step_deg") or 15.0),
        range_from=float(params.get("range_from") or 0.0),
        range_to=float(params.get("range_to") or 360.0),
        target=float(params.get("target") or 19.0),
        cancel_check=cancel,
        on_step=emit,
        **{str(k): str(v) for k, v in ids.items()},
    )
    data = result.to_json()
    data["steps"] = len(result.events)
    return result.ok, data, "" if result.ok else _events_err(result.events)


_PRINT_ID_KEYS = ("print_menu_id", "printer_combo_id", "file_name_id", "save_button_id")


def _ch_export_report(params: Dict[str, Any], emit: Any, cancel: Any) -> Tuple[bool, Dict[str, Any], str]:
    from src.executor.uia.report import export_report, extract_text_layer

    pdf = params.get("pdf")
    if not pdf:
        raise ValueError("缺参数 pdf（输出 PDF 绝对路径）")
    ids = params.get("ids") or {}
    if not isinstance(ids, dict):
        raise ValueError("参数 ids 必须是对象（控件 id 逃生舱：report.ps1 是骨架，首跑用它钉 id）")
    raw_mode = params.get("mode")
    if raw_mode in (None, ""):
        mode = "print" if any(k in ids for k in _PRINT_ID_KEYS) else "auto"
    else:
        mode = str(raw_mode).strip().lower()
    render_full = True if params.get("render_full") is None else bool(params.get("render_full"))
    events = export_report(
        pdf,
        target_pid=int(params.get("target_pid") or 0),
        mode=mode,
        render_full=render_full,
        cancel_check=cancel,
        on_step=emit,
        **{str(k): str(v) for k, v in ids.items()},
    )
    ok = _ev_ok(events)
    data: Dict[str, Any] = {"steps": len(events), "pdf": str(pdf), "mode": mode}
    if not ok:
        return False, data, _events_err(events)
    try:
        text = extract_text_layer(pdf)
        data["text_chars"] = len(text)
        data["pages"] = text.count("===== PAGE")
    except Exception as exc:                      # 打印段成了、文本层挂了：如实分段报
        return False, data, f"导出成功但文本层提取失败：{type(exc).__name__}：{exc}"
    return True, data, ""


def _ch_launch_dialux(params: Dict[str, Any], emit: Any, cancel: Any) -> Tuple[bool, Dict[str, Any], str]:
    """启动 DIALux（可选打开工程），等到主窗口和工程/主页都就绪。

    为什么把它做成一个通道，而不是让界面自己 subprocess：启动必须走 WMI
    （``clean_launch``），Popen 会被宿主沙箱注入 tsbx.dll，计算进程直接 fail-fast
    （根因见 docs/rootcause_sandbox_dll_20261126.md）。界面层没有这条约束，
    也不该有。
    """
    import tempfile

    evo_raw = str(params.get("evo") or "").strip()
    if evo_raw and not Path(evo_raw).is_file():
        return False, {}, f"工程文件不存在：{evo_raw}"

    import sys as _sys

    here = Path(__file__).resolve().parent
    if str(here) not in _sys.path:
        _sys.path.insert(0, str(here))
    from clean_launch import launch, wait_for_frame, wait_project_loaded
    from src.executor.uia.driver import StepEvent

    if evo_raw:
        work = params.get("work") or str(Path(evo_raw).parent)
    else:
        work = params.get("work") or str(Path(tempfile.gettempdir()) / "guangshu_clean_launch")
    if cancel():
        return False, {}, "已取消（还没启动）"

    if evo_raw:
        emit(StepEvent(name="dlx-launch", title="启动 DIALux", ok=True,
                       detail="打开 " + Path(evo_raw).name, progress=10.0))
        pid = int(launch(Path(evo_raw), Path(str(work))))
    else:
        emit(StepEvent(name="dlx-launch", title="启动 DIALux", ok=True,
                       detail="启动空白 DIALux（稍后由图纸 STF 自动建新工程）", progress=10.0))
        pid = int(launch(None, Path(str(work))))
    emit(StepEvent(name="dlx-pid", title="进程已起", ok=True,
                   detail=f"pid={pid}", progress=40.0))

    frame = wait_for_frame(pid, Path(str(work)))
    emit(StepEvent(name="dlx-frame", title="主窗口出现", ok=bool(frame),
                   detail=frame or "等不到窗口", progress=70.0))
    if not frame:
        return False, {"pid": pid}, "DIALux 起来了但没有窗口"

    loaded = wait_project_loaded(pid, expect_project=bool(evo_raw))
    if evo_raw:
        emit(StepEvent(name="dlx-loaded", title="工程加载完成", ok=bool(loaded),
                       detail="Project: Loaded" if loaded else "等不到 Project: Loaded",
                       progress=95.0))
        if not loaded:
            return False, {"pid": pid, "frame": frame}, \
                "窗口起来了，但工程没有加载完成（大工程要更久；先别落灯）"
        return True, {"pid": pid, "frame": frame, "evo": evo_raw}, ""

    emit(StepEvent(name="dlx-loaded", title="主界面就绪", ok=bool(loaded),
                   detail="Update check beendet" if loaded else "等不到主界面就绪信号",
                   progress=95.0))
    if not loaded:
        return False, {"pid": pid, "frame": frame}, \
            "窗口起来了，但 DIALux 主界面尚未完成初始化（稍后再试）"
    return True, {"pid": pid, "frame": frame, "evo": None, "mode": "empty"}, ""


def _ch_calculate(params: Dict[str, Any], emit: Any, cancel: Any) -> Tuple[bool, Dict[str, Any], str]:
    """触发 DIALux 计算并等到结果就绪。

    为什么需要它：``export_report`` 只导出、不触发计算，``ugr`` 顺带算但只算眩光。
    少了这一条，「算完读数」导出的永远是上一轮的数。
    """
    from src.executor.uia.calc import calculate, calculate_succeeded

    events = calculate(
        process_name=str(params.get("process_name") or "DIALux_x64"),
        timeout_s=int(params.get("timeout_s") or 900),
        calc_button_id=str(params.get("calc_button_id") or ""),
        target_pid=int(params.get("target_pid") or 0),
        save_after=True if params.get("save_after") is None else bool(params.get("save_after")),
        cancel_check=cancel,
        on_step=emit,
    )
    ok = calculate_succeeded(events)
    data = {"steps": len(events),
            "via": next((e.detail for e in events if e.name == "calc-wait"), "")}
    return ok, data, "" if ok else _events_err(events)


ACTIONS: Dict[str, Channel] = {
    "calculate": _ch_calculate,
    "launch_dialux": _ch_launch_dialux,
    "import_stf": _ch_import_stf,
    "import_luminaire": _ch_import_luminaire,
    "place_luminaires": _ch_place_luminaires,
    "place_luminaire_at": _ch_place_luminaire_at,
    "replace_luminaires": _ch_replace_luminaires,
    "place_furniture": _ch_place_furniture,
    "calc_surfaces": _ch_calc_surfaces,
    "calc_points": _ch_calc_points,
    "ugr": _ch_ugr,
    "export_report": _ch_export_report,
}


# ------------------------------------------------------------------ 入口
def _receipt(action: str, ok: bool, data: Dict[str, Any] | None = None, err: str = "") -> None:
    print(json.dumps({"type": "receipt", "ok": bool(ok), "action": action,
                      "data": data or {}, "err": err}, ensure_ascii=False), flush=True)


def main(argv: Any = None) -> int:
    ap = argparse.ArgumentParser(prog="real_action.py", description="光枢真机动作 runner（UIA→DIALux）")
    ap.add_argument("action", nargs="?", default="", help="动作名；--list 看清单")
    ap.add_argument("--params-json", default="{}", help="动作参数（JSON 对象）")
    ap.add_argument("--params-file", default="",
                    help="从文件读动作参数（UTF-8 JSON）。多行参数用这个："
                         "命令行会被 shell 吃掉引号，--params-json 只适合短参数")
    ap.add_argument("--list", action="store_true", help="列出可用动作后退出")
    args = ap.parse_args(argv)

    if args.list:
        print(json.dumps({"actions": sorted(ACTIONS)}, ensure_ascii=False))
        return 0

    logging.basicConfig(stream=sys.stderr, level=logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")
    signal.signal(signal.SIGTERM, _mark_cancel)
    signal.signal(signal.SIGINT, _mark_cancel)

    if args.action not in ACTIONS:
        _receipt(args.action or "?", False,
                 err=f"未知动作：{args.action or '（空）'}；--list 看清单（{'、'.join(sorted(ACTIONS))}）")
        return 1
    try:
        if args.params_file:
            params = json.loads(Path(args.params_file).read_text(encoding="utf-8"))
        else:
            params = json.loads(args.params_json or "{}")
        if not isinstance(params, dict):
            raise ValueError("参数必须是 JSON 对象")
    except (ValueError, json.JSONDecodeError) as exc:
        _receipt(args.action, False, err=f"参数不是合法 JSON：{exc}")
        return 1

    try:
        ok, data, err = ACTIONS[args.action](params, _emit, _cancelled)
    except Exception as exc:                      # 通道异常一律收成人话（不甩栈）
        _receipt(args.action, False, err=f"{type(exc).__name__}：{exc}")
        return 1
    _receipt(args.action, bool(ok), data=data, err=err)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
