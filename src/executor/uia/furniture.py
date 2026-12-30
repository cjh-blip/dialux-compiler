"""DIALux FurnitureTool 通道：支持 B（内置家具库）→ A（.3ds 导入）→ Cuboid 三级降级与逐件层级回执。"""
from __future__ import annotations

import base64
import logging
import re
import subprocess
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from src.core.env import NO_WINDOW, powershell_exe, resource_path

from .driver import StepEvent, _parse

logger = logging.getLogger(__name__)

FURNITURE_PS1 = resource_path("src/executor/uia/furniture.ps1")

_STEPS = {
    "furniture-tool": "切换家具工具",
    "furniture-catalog": "选择内置家具库模型",
    "furniture-import": "导入 .3ds 3D 家具模型",
    "furniture-dimensions": "写入家具尺寸",
    "furniture-position": "写入家具位置",
    "furniture-tier": "确认命中层级",
    "furniture-fallback": "家具降级尝试",
    "furniture-save": "保存工程",
    "furniture-done": "完成",
}

_TIER_ALIASES = {
    "b": "B",
    "catalog": "B",
    "builtin": "B",
    "a": "A",
    "import_3ds": "A",
    "3ds": "A",
    "cuboid": "Cuboid",
}

_TIER_RE = re.compile(r"\btier=(B|A|Cuboid)\b")
_FALLBACK_RE = re.compile(r"\bfrom=(B|A|Cuboid)\s+to=(B|A|Cuboid)(?:\s+reason=(.*))?$")


def _b64_utf8(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def _normalize_tier(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    return _TIER_ALIASES.get(str(raw).strip().lower())


def _extract_catalog_spec(furniture: dict) -> Optional[Dict[str, str]]:
    entry = furniture.get("catalog_entry")
    if isinstance(entry, dict):
        ui_name = str(entry.get("ui_name") or entry.get("item") or entry.get("name") or "").strip()
        ui_cat = str(entry.get("ui_category") or entry.get("category") or "").strip()
        search_q = str(entry.get("search_query") or entry.get("search") or ui_name).strip()
        if ui_name:
            return {"ui_category": ui_cat, "ui_name": ui_name, "search_query": search_q or ui_name}
    top_name = str(furniture.get("catalog_item") or furniture.get("ui_name") or "").strip()
    if top_name:
        top_cat = str(furniture.get("catalog_category") or furniture.get("ui_category") or "").strip()
        top_q = str(furniture.get("catalog_search") or furniture.get("search_query") or top_name).strip()
        return {"ui_category": top_cat, "ui_name": top_name, "search_query": top_q or top_name}
    return None


def _extract_3ds_path(furniture: dict) -> Optional[str]:
    raw = furniture.get("model_3ds_path") or furniture.get("model_path")
    if raw is None:
        return None
    val = str(raw).strip()
    return val or None


def resolve_fallback_chain(furniture: dict) -> List[str]:
    """解析单件家具的可执行三级降级链（按 B → A → Cuboid 优先级，自动过滤缺参层级）。"""
    has_b = _extract_catalog_spec(furniture) is not None
    has_a = _extract_3ds_path(furniture) is not None

    def _usable(tier: str) -> bool:
        if tier == "B":
            return has_b
        if tier == "A":
            return has_a
        return tier == "Cuboid"

    chain: List[str] = []
    raw_chain = furniture.get("fallback_chain")
    if isinstance(raw_chain, (list, tuple)) and raw_chain:
        for item in raw_chain:
            norm = _normalize_tier(item)
            if norm and _usable(norm) and norm not in chain:
                chain.append(norm)
        if not chain:
            chain.append("Cuboid")
        return chain

    requested = _normalize_tier(furniture.get("tier") or furniture.get("placement_mode"))
    if requested == "Cuboid":
        return ["Cuboid"]
    if requested == "A":
        if has_a:
            chain.append("A")
        chain.append("Cuboid")
        return chain
    if requested == "B":
        if has_b:
            chain.append("B")
        if has_a:
            chain.append("A")
        chain.append("Cuboid")
        return chain

    # 未显式声明 tier/fallback_chain：按可用资产自动 B → A → Cuboid（纯旧 IR 记录落 Cuboid）
    if has_b:
        chain.append("B")
    if has_a:
        chain.append("A")
    chain.append("Cuboid")
    return chain


def build_furniture_command(
    furniture: dict,
    *,
    tier: str = "Cuboid",
    process_name: str = "DIALux_x64",
    target_pid: int = 0,
    save: bool = True,
) -> List[str]:
    """构造单层级（B / A / Cuboid）的 furniture.ps1 命令行参数（纯 ASCII 传递，中文走 UTF-8 Base64）。"""
    _validate_furniture(furniture)
    norm_tier = _normalize_tier(tier) or "Cuboid"
    bbox = [float(value) for value in furniture["bbox"]]
    width = bbox[2] - bbox[0]
    length = bbox[3] - bbox[1]
    height = float(furniture["height_m"])

    pos = furniture.get("placement_pos_m") if norm_tier == "B" else None
    if not (isinstance(pos, (list, tuple)) and len(pos) == 3):
        pos = furniture.get("center_m")
    if isinstance(pos, (list, tuple)) and len(pos) == 3:
        cx, cy, base_z = float(pos[0]), float(pos[1]), float(pos[2])
    else:
        cx = (bbox[0] + bbox[2]) / 2.0
        cy = (bbox[1] + bbox[3]) / 2.0
        base_z = float(furniture.get("base_z") or 0.0)

    if norm_tier == "Cuboid":
        # Cuboid -Width/-Length 已按世界 X/Y 轴对齐且质心居中，不能继承 Tier B 的目录匹配旋转角
        rot_z = float(furniture.get("rotation") or 0.0)
    else:
        rot_raw = furniture.get("rotation_z_deg")
        if rot_raw is None:
            rot_raw = furniture.get("rotation", 0.0)
        rot_z = float(rot_raw or 0.0)

    target_dims = furniture.get("target_dims_m")
    has_target_dims = (
        isinstance(target_dims, (list, tuple))
        and len(target_dims) == 3
        and all(float(v) > 0 for v in target_dims)
    )

    mode_map = {"B": "catalog", "A": "import_3ds", "Cuboid": "cuboid"}
    cmd = [
        powershell_exe(), "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(FURNITURE_PS1),
        "-Name", _ascii_name(furniture["id"]),
        "-Width", str(width),
        "-Length", str(length),
        "-Height", str(height),
        "-CenterX", str(cx),
        "-CenterY", str(cy),
        "-BaseZ", str(base_z),
        "-ProcessName", process_name,
        "-Mode", mode_map[norm_tier],
    ]
    if target_pid:
        cmd += ["-TargetPid", str(int(target_pid))]
    if not save:
        cmd += ["-NoSave"]

    if norm_tier == "B":
        cat = _extract_catalog_spec(furniture)
        if cat is None:
            raise ValueError(f"家具 {furniture['id']} 走 B 层级但缺少 catalog_entry.ui_name")
        if cat["ui_category"]:
            cmd += ["-CatalogCategoryB64", _b64_utf8(cat["ui_category"])]
        cmd += [
            "-CatalogItemB64", _b64_utf8(cat["ui_name"]),
            "-CatalogSearchB64", _b64_utf8(cat["search_query"]),
            "-RotationZ", str(rot_z),
        ]
        if has_target_dims:
            cmd += [
                "-SizeX", str(float(target_dims[0])),
                "-SizeY", str(float(target_dims[1])),
                "-SizeZ", str(float(target_dims[2])),
                "-ApplySizeOverride",
            ]
    elif norm_tier == "A":
        path_3ds = _extract_3ds_path(furniture)
        if not path_3ds:
            raise ValueError(f"家具 {furniture['id']} 走 A 层级但缺少 model_3ds_path")
        cmd += [
            "-Model3dsPathB64", _b64_utf8(path_3ds),
            "-RotationZ", str(rot_z),
        ]
        if path_3ds.isascii():
            cmd += ["-Model3dsPath", path_3ds]
        if has_target_dims:
            cmd += [
                "-SizeX", str(float(target_dims[0])),
                "-SizeY", str(float(target_dims[1])),
                "-SizeZ", str(float(target_dims[2])),
                "-ApplySizeOverride",
            ]
    else:
        if abs(rot_z) > 1e-6:
            cmd += ["-RotationZ", str(rot_z)]

    return cmd


def _run_tier_attempt(
    cmd: List[str],
    *,
    tier: str,
    is_final_tier: bool,
    timeout_s: int,
    cancel_check: Optional[Callable[[], bool]],
    on_step: Optional[Callable[[StepEvent], None]],
) -> Tuple[List[StepEvent], bool, bool, str]:
    """执行单个层级的 PowerShell 驱动进程，返回 (events, ok, cancelled, fail_detail)。"""
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            **NO_WINDOW,
        )
    except OSError as exc:
        raise RuntimeError(f"起不了家具 PowerShell 驱动：{exc}") from exc

    events: List[StepEvent] = []
    cancelled = False
    failed = False
    fail_detail = ""
    assert proc.stdout is not None
    for line in proc.stdout:
        if cancel_check is not None and cancel_check():
            proc.kill()
            cancelled = True
            break
        parsed = _parse(line)
        if parsed is None:
            if line.strip():
                logger.debug("家具驱动输出（非 STEP）：%s", line.rstrip())
            continue
        name, ok, detail = parsed
        if name == "furniture-done" and ok and "tier=" not in detail:
            detail = f"{detail} tier={tier}".strip()
        event = StepEvent(
            name=name,
            title=_STEPS.get(name, name),
            ok=ok,
            detail=detail,
            progress=min(100.0, (len(events) + 1) / len(_STEPS) * 100.0),
        )
        if not ok:
            failed = True
            fail_detail = detail or name
            if is_final_tier:
                events.append(event)
                if on_step is not None:
                    on_step(event)
            break
        events.append(event)
        if on_step is not None:
            on_step(event)

    try:
        rc = proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        logger.error("家具驱动超时 %ds，已终止", timeout_s)
        rc = -1
        if not failed and not cancelled:
            failed = True
            fail_detail = f"timeout-{timeout_s}s"
            if is_final_tier:
                ev = StepEvent("furniture-timeout", "家具驱动超时", False, fail_detail, 100.0)
                events.append(ev)
                if on_step is not None:
                    on_step(ev)

    stderr = (proc.stderr.read() if proc.stderr else "") or ""
    if stderr.strip():
        logger.warning("家具驱动 stderr：%s", stderr.strip()[:500])

    if cancelled:
        ev = StepEvent(
            "cancelled", "已停止", False,
            "停在家具放置中途，DIALux 里可能保留半成品",
            events[-1].progress if events else 0.0,
        )
        events.append(ev)
        if on_step is not None:
            on_step(ev)
        return events, False, True, "cancelled"

    if not failed and (rc not in (0, None) or not events):
        failed = True
        fail_detail = f"exit={rc}" if events else f"no-step-events(exit={rc})"
        if is_final_tier:
            ev = StepEvent("furniture-fail", "家具放置失败", False, fail_detail, 100.0)
            events.append(ev)
            if on_step is not None:
                on_step(ev)

    return events, (not failed and bool(events)), False, fail_detail


def place_furniture(
    furniture: dict,
    *,
    process_name: str = "DIALux_x64",
    target_pid: int = 0,
    save: bool = True,
    timeout_s: int = 180,
    cancel_check: Optional[Callable[[], bool]] = None,
    on_step: Optional[Callable[[StepEvent], None]] = None,
) -> List[StepEvent]:
    """在当前 DIALux 工程中放置一个家具记录，按 B → A → Cuboid 自动降级。"""
    if not FURNITURE_PS1.exists():
        raise FileNotFoundError(f"家具驱动脚本缺失：{FURNITURE_PS1}")
    _validate_furniture(furniture)

    chain = resolve_fallback_chain(furniture)
    all_events: List[StepEvent] = []

    for idx, tier in enumerate(chain):
        is_final = idx == len(chain) - 1
        cmd = build_furniture_command(
            furniture,
            tier=tier,
            process_name=process_name,
            target_pid=target_pid,
            save=save,
        )
        attempt_events, ok, cancelled, fail_detail = _run_tier_attempt(
            cmd,
            tier=tier,
            is_final_tier=is_final,
            timeout_s=timeout_s,
            cancel_check=cancel_check,
            on_step=on_step,
        )
        all_events.extend(attempt_events)
        if cancelled or ok or is_final:
            return all_events

        next_tier = chain[idx + 1]
        fb_event = StepEvent(
            name="furniture-fallback",
            title=_STEPS["furniture-fallback"],
            ok=True,
            detail=f"from={tier} to={next_tier} reason={fail_detail or 'failed'}",
            progress=min(95.0, (len(all_events) + 1) / len(_STEPS) * 100.0),
        )
        all_events.append(fb_event)
        if on_step is not None:
            on_step(fb_event)

    return all_events


def extract_tier_receipt(furniture: dict, events: Sequence[StepEvent]) -> Dict[str, Any]:
    """从家具输入与 STEP 事件流中提取标准化层级回执（requested_tier / hit_tier / tier_trace）。"""
    chain = resolve_fallback_chain(furniture)
    requested_tier = chain[0]
    ok = bool(events) and all(getattr(e, "ok", False) for e in events)

    trace: List[Dict[str, Any]] = []
    for ev in events:
        if getattr(ev, "name", "") == "furniture-fallback":
            m = _FALLBACK_RE.search(str(getattr(ev, "detail", "") or ""))
            if m:
                trace.append({
                    "tier": m.group(1),
                    "ok": False,
                    "detail": (m.group(3) or "failed").strip(),
                })

    hit_tier: Optional[str] = None
    if ok:
        for ev in reversed(events):
            if getattr(ev, "name", "") in ("furniture-done", "furniture-tier", "furniture-position"):
                m = _TIER_RE.search(str(getattr(ev, "detail", "") or ""))
                if m:
                    hit_tier = m.group(1)
                    break
        if hit_tier is None:
            hit_tier = requested_tier
        trace.append({"tier": hit_tier, "ok": True, "detail": "placed"})
    elif events:
        last_ev = events[-1]
        attempted = {t["tier"] for t in trace}
        rem = [t for t in chain if t not in attempted]
        failed_tier = rem[0] if rem else chain[-1]
        trace.append({
            "tier": failed_tier,
            "ok": False,
            "detail": str(getattr(last_ev, "detail", "") or getattr(last_ev, "name", "failed")),
        })

    return {
        "item_id": str(furniture.get("id") or ""),
        "requested_tier": requested_tier,
        "hit_tier": hit_tier,
        "fallback_chain": chain,
        "tier_trace": trace,
        "ok": ok,
    }


def place_furniture_batch(
    items: Sequence[dict],
    *,
    process_name: str = "DIALux_x64",
    target_pid: int = 0,
    save: bool = True,
    timeout_s: int = 180,
    max_consecutive_failures: int = 3,
    cancel_check: Optional[Callable[[], bool]] = None,
    on_step: Optional[Callable[[StepEvent], None]] = None,
) -> Tuple[List[StepEvent], Dict[str, Any]]:
    """批量摆放家具：仅末件保存，逐件回报命中层级与汇总计数；连续失败达阈值即熔断。"""
    if not items:
        raise ValueError("家具批量清单不能为空")

    all_events: List[StepEvent] = []
    item_receipts: List[Dict[str, Any]] = []
    by_tier: Dict[str, int] = {"B": 0, "A": 0, "Cuboid": 0}
    max_fail_limit = int(max_consecutive_failures or 0)
    placed = 0
    failed = 0
    consecutive_failures = 0
    circuit_broken = False
    cancelled = False
    saved_any = False
    total = len(items)

    for idx, item in enumerate(items):
        if cancel_check is not None and cancel_check():
            cancelled = True
            ev = StepEvent("cancelled", "已停止", False, f"stopped at {idx}/{total}", 100.0)
            all_events.append(ev)
            if on_step is not None:
                on_step(ev)
            break
        item_save = bool(save) and (idx == total - 1)
        evs = place_furniture(
            item,
            process_name=process_name,
            target_pid=target_pid,
            save=item_save,
            timeout_s=timeout_s,
            cancel_check=cancel_check,
            on_step=on_step,
        )
        all_events.extend(evs)
        if any(e.name == "cancelled" for e in evs) or (cancel_check is not None and cancel_check()):
            cancelled = True
            break
        rec = extract_tier_receipt(item, evs)
        item_receipts.append(rec)
        if rec["ok"]:
            placed += 1
            consecutive_failures = 0
            if item_save:
                saved_any = True
            ht = rec["hit_tier"]
            if ht in by_tier:
                by_tier[ht] += 1
        else:
            failed += 1
            consecutive_failures += 1
            if max_fail_limit > 0 and consecutive_failures >= max_fail_limit:
                circuit_broken = True
                ev = StepEvent(
                    "furniture-circuit-break",
                    "家具批量熔断",
                    False,
                    f"consecutive_failures={consecutive_failures} at {idx + 1}/{total}",
                    100.0,
                )
                all_events.append(ev)
                if on_step is not None:
                    on_step(ev)
                break

    summary = {
        "steps": len(all_events),
        "save": saved_any,
        "save_requested": bool(save),
        "saved": saved_any,
        "cancelled": cancelled,
        "requested": total,
        "placed": placed,
        "failed": failed,
        "circuit_broken": circuit_broken,
        "by_tier": by_tier,
        "items": item_receipts,
    }
    return all_events, summary


def _validate_furniture(furniture: dict) -> None:
    required = ("id", "room_id", "bbox", "height_m")
    missing = [key for key in required if key not in furniture]
    if missing:
        raise ValueError(f"家具缺少字段：{','.join(missing)}")
    if not furniture["room_id"]:
        raise ValueError(f"家具 {furniture['id']} 缺少 room_id")
    if len(furniture["bbox"]) != 4:
        raise ValueError(f"家具 {furniture['id']} bbox 必须有 4 个值")
    if float(furniture["height_m"]) <= 0:
        raise ValueError(f"家具 {furniture['id']} height_m 必须为正")


def _ascii_name(value: object) -> str:
    name = str(value)
    encoded = name.encode("ascii", errors="ignore").decode("ascii")
    return encoded or "FURNITURE"
