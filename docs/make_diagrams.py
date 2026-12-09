# -*- coding: utf-8 -*-
"""生成 README 配图（数据流图，不是文件树）。

跑：`python docs/make_diagrams.py`
依赖：matplotlib（中文用系统 Microsoft YaHei）

为什么把画图代码入库：README 里的图和代码会漂移。图是脚本生成的，
改完流程重跑一遍就一致；换成截图或网上找的图，就再也对不上了。
"""
from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

DOCS = Path(__file__).resolve().parent

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
plt.rcParams["axes.unicode_minus"] = False

INK = "#0F172A"
SUB = "#475569"
MUTED = "#94A3B8"
OK = "#15803D"
OK_BG = "#F0FDF4"
BAD = "#B91C1C"
BAD_BG = "#FEF2F2"
LINE = "#E2E8F0"
CARD = "#FFFFFF"


def canvas(w, h):
    fig = plt.figure(figsize=(w, h), dpi=200)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, w)
    ax.set_ylim(0, h)
    ax.axis("off")
    ax.add_patch(plt.Rectangle((0, 0), w, h, color="#FFFFFF", zorder=0))
    return fig, ax


def box(ax, x, y, w, h, fc=CARD, ec=LINE, lw=1.2, r=0.10, z=2):
    ax.add_patch(FancyBboxPatch((x, y), w, h,
                                boxstyle="round,pad=0,rounding_size=%s" % r,
                                facecolor=fc, edgecolor=ec, linewidth=lw, zorder=z))


def txt(ax, x, y, s, size=10, color=INK, weight="normal", ha="left", va="center"):
    ax.text(x, y, s, fontsize=size, color=color, fontweight=weight,
            ha=ha, va=va, zorder=5)


def arrow(ax, x1, y1, x2, y2, color=MUTED, lw=1.4):
    ax.add_patch(FancyArrowPatch((x1, y1), (x2, y2), arrowstyle="-|>",
                                 mutation_scale=13, color=color, linewidth=lw,
                                 shrinkA=0, shrinkB=0, zorder=3))


def pipeline():
    W, H = 11.6, 5.4
    fig, ax = canvas(W, H)
    txt(ax, 0.45, 4.95, "驱动层 · 六步真机链", 17, INK, "bold")
    txt(ax, 0.45, 4.62, "DIALux 没有 API —— 全靠 UIA 元素树点出来的每一步", 10.5, SUB)

    steps = [
        ("① 启动", "WMI 拉起 evo", "主窗口句柄为空\n→ 按 pid 定位"),
        ("② 建房间", "STF 导入", "11 步向导\n顶点回环 11/11"),
        ("③ 导型号", "IES 入库", "回执实锤\ncatalog got=…"),
        ("④ 落灯", "按坐标放置", "12/12，去重幂等\n容差 5 cm"),
        ("⑤ 计算", "触发运算", "照度 / UGR\n逐工作面"),
        ("⑥ 导出", "打印通道", "Print to PDF\n唯一出口"),
    ]
    n = len(steps)
    bw, gap = 1.62, 0.24
    total = n * bw + (n - 1) * gap
    x0 = (W - total) / 2
    y, bh = 1.62, 2.45

    for i, (name, sub, fact) in enumerate(steps):
        x = x0 + i * (bw + gap)
        box(ax, x, y, bw, bh)
        box(ax, x, y + bh - 0.36, bw, 0.36, fc="#EFF6FF", ec=LINE, r=0.10, z=3)
        txt(ax, x + 0.12, y + bh - 0.18, name, 10, "#1D4ED8", "bold")
        txt(ax, x + 0.12, y + bh - 0.68, sub, 8.8, INK, "bold")
        ax.text(x + 0.12, y + bh - 1.02, fact, fontsize=7.9, color=SUB,
                va="top", ha="left", zorder=5, linespacing=1.5)
        if i < n - 1:
            arrow(ax, x + bw + 0.02, y + bh / 2, x + bw + gap - 0.02, y + bh / 2, "#1D4ED8")

    box(ax, 0.45, 0.30, W - 0.9, 1.05, fc=BAD_BG, ec="#FECACA", r=0.08)
    txt(ax, 0.70, 1.06, "真机上挖出来的四个坑", 9.6, BAD, "bold")
    pits = [
        "隐形 76×35 辅助窗被当成主窗  →  取面积最大的顶层窗",
        "列表「默认动作」是双击不是选中  →  accSelect",
        "模态框阻塞同步 SendMessage  →  ABORTIFHUNG + 兜底点「是」",
        "写死 Top>130 被横幅顶低全跳过  →  删位置阈值，按名字匹配",
    ]
    yy = 0.83
    for i, p in enumerate(pits):
        col = i % 2
        txt(ax, 0.70 + col * 5.30, yy, "· " + p, 7.9, "#7F1D1D")
        if col == 1:
            yy -= 0.26

    fig.savefig(DOCS / "pipeline.png", facecolor="white")
    plt.close(fig)


def honesty():
    W, H = 11.0, 3.9
    fig, ax = canvas(W, H)
    txt(ax, 0.45, 3.50, "同一个「全绿」回执，两种真相", 16, INK, "bold")
    txt(ax, 0.45, 3.20, "回执说 placed=12、流程全绿 —— 但灯是错的，数是对的", 10, SUB)

    box(ax, 0.45, 0.55, 4.85, 2.35, fc=BAD_BG, ec="#FECACA", lw=1.4)
    txt(ax, 0.72, 2.55, "修之前", 9.5, BAD, "bold")
    txt(ax, 0.72, 2.15, "placed = 12 / 12", 13, BAD, "bold")
    txt(ax, 0.72, 1.80, "流程四步全绿", 9.5, "#7F1D1D")
    txt(ax, 0.72, 1.45, "实际落下：12 盏 20 lm 占位灯", 9.5, "#7F1D1D")
    txt(ax, 0.72, 1.05, "Ē = 1.87 lx", 20, BAD, "bold")
    txt(ax, 0.72, 0.72, "没人报错，报告也照出", 8.6, "#7F1D1D")

    box(ax, 5.70, 0.55, 4.85, 2.35, fc=OK_BG, ec="#BBF7D0", lw=1.4)
    txt(ax, 5.97, 2.55, "修之后", 9.5, OK, "bold")
    txt(ax, 5.97, 2.15, "placed = 12 / 12", 13, OK, "bold")
    txt(ax, 5.97, 1.80, "缺型号 → 人话失败，不再猜", 9.5, "#166534")
    txt(ax, 5.97, 1.45, "实际落下：12 盏 Opple 3500 lm", 9.5, "#166534")
    txt(ax, 5.97, 1.05, "Ē = 516 lx", 20, OK, "bold")
    txt(ax, 5.97, 0.72, "$\\mathrm{U_0}$ 0.52 · LPD 7.5 W/m²", 8.6, "#166534")

    arrow(ax, 5.35, 1.72, 5.66, 1.72, MUTED, 1.6)

    fig.savefig(DOCS / "honesty.png", facecolor="white")
    plt.close(fig)


def routes():
    W, H = 9.6, 3.6
    fig, ax = canvas(W, H)
    txt(ax, 0.45, 3.20, "没有 API 的专业软件，四条路", 15.5, INK, "bold")
    txt(ax, 0.45, 2.92, "前三条都栽在「窗口一动就失灵 / 慢且脆 / 不可复现」", 9.8, SUB)

    rows = [
        ("纯坐标点击", "窗口一动就失灵", BAD, BAD_BG),
        ("图像识别", "慢、脆、难维护", BAD, BAD_BG),
        ("人工操作", "慢，且不可复现", BAD, BAD_BG),
        ("UIA 元素树（本仓）", "可计划、可重放、可断言", OK, OK_BG),
    ]
    y = 2.35
    for name, note, c, bg in rows:
        box(ax, 0.45, y, 8.70, 0.46, fc=bg, ec=LINE, r=0.06)
        txt(ax, 0.68, y + 0.23, name, 10, c, "bold")
        txt(ax, 4.10, y + 0.23, note, 9.2, c)
        y -= 0.55

    fig.savefig(DOCS / "routes.png", facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    pipeline()
    honesty()
    routes()
    print("wrote docs/pipeline.png docs/honesty.png docs/routes.png")
