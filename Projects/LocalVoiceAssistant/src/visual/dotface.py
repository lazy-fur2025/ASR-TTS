#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dotface.py —— 终端里的动态点阵颜文字

只有眼睛、嘴巴和腮红，全部由  .  -  *  +  /  这些字符实时点出来，
没有脸的轮廓：两只点阵眼睛会眨，嘴巴会换形状，
旁边还有小星星绕着闪，观感类似 ascii.live 那种"活的"字符动画。

用法:
    python dotface.py            # 开始播放
    python dotface.py --fps 30   # 指定帧率 (默认 24)
    python dotface.py --plain    # 关闭颜色, 只用字符
    python dotface.py --once     # 只打印一帧纯文本 (预览 / 截图用)

播放时按 q 或 Ctrl+C 退出。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import shutil
import sys
import time
import unicodedata

from pathlib import Path

# ============================ 终端控制 ============================

CSI = "\x1b["
RESET = CSI + "0m"
HIDE_CURSOR = CSI + "?25l"
SHOW_CURSOR = CSI + "?25h"
ALT_ON = CSI + "?1049h"      # 进入备用屏幕, 退出后原终端内容还回来
ALT_OFF = CSI + "?1049l"
SYNC_START = CSI + "?2026h"  # 同步输出, 避免现代终端逐行刷新产生撕裂/闪烁
SYNC_END = CSI + "?2026l"

SY = 0.5                     # 终端字符高约等于宽的 2 倍, 用来做纵横比校正


def fg(rgb):
    return CSI + "38;2;%d;%d;%dm" % rgb


def _keep(i, alpha):
    """确定性抽稀: 同一个点每帧的选择结果一致, 所以淡出看起来是"逐渐消失"而不是闪烁。"""
    if alpha >= 1.0:
        return True
    if alpha <= 0.0:
        return False
    h = (i * 2246822519) & 0xFFFFFFFF
    h ^= h >> 13
    h = (h * 2654435761) & 0xFFFFFFFF
    return (h % 997) * 0.001 < alpha


# ============================ 画布 ============================


class Canvas:
    """字符画布: 每个格子存一个字符和一种颜色 (宽字符占两格, 右半格存空串)。"""

    def __init__(self, w, h):
        self.w = w
        self.h = h
        self.ch = [[" "] * w for _ in range(h)]
        self.col = [[None] * w for _ in range(h)]

    def put(self, x, y, ch, color=None):
        xi = int(x + 0.5)
        yi = int(y + 0.5)
        if not (0 <= xi < self.w and 0 <= yi < self.h):
            return
        w_ch = _char_width(ch)
        if w_ch == 2 and xi + 1 >= self.w:
            return
        row_ch = self.ch[yi]
        row_col = self.col[yi]
        # 若覆盖了某个宽字符的右半格, 先把它的左半格清成空格, 避免残影
        if row_ch[xi] == "" and xi > 0:
            row_ch[xi - 1] = " "
            row_col[xi - 1] = None
        # 若覆盖了某个宽字符的左半格, 清掉它的右半格占位
        if xi + 1 < self.w and row_ch[xi + 1] == "":
            row_ch[xi + 1] = " "
            row_col[xi + 1] = None
        row_ch[xi] = ch
        row_col[xi] = color
        if w_ch == 2:
            if xi + 2 < self.w and row_ch[xi + 2] == "":
                row_ch[xi + 2] = " "
                row_col[xi + 2] = None
            row_ch[xi + 1] = ""
            row_col[xi + 1] = color

    def render(self, color=True):
        out = []
        for y in range(self.h):
            row_ch = self.ch[y]
            row_col = self.col[y]
            parts = [CSI, str(y + 1), ";1H"]
            cur = None
            for x in range(self.w):
                ch = row_ch[x]
                if ch == "":
                    continue
                if color:
                    c = row_col[x]
                    if c != cur:
                        cur = c
                        parts.append(RESET if c is None else fg(c))
                parts.append(ch)
            if color:
                parts.append(RESET)
            out.append("".join(parts))
        return "".join(out)

    def text(self):
        return "\n".join("".join(row).rstrip() for row in self.ch)


# ============================ 画线 / 画点 ============================


def draw_path(cv, uv, ch, color, cx, cy, sx, sy,
              spacing=1.15, closed=False, alpha=1.0):
    """把一串 (u, v) 曲线采样成均匀的点, 画到画布上。

    uv       : uv 空间里的密集采样点
    spacing  : 点与点的间距 (单位: 字符格)
    color    : RGB 元组, 或者 f(u, v) -> RGB
    alpha    : <1 时按哈希抽稀, 用来做淡出
    """
    if not uv:
        return
    if closed and uv[0] != uv[-1]:
        uv = list(uv) + [uv[0]]
    pts = [(cx + u * sx, cy + v * sy) for (u, v) in uv]

    cum = [0.0]
    for i in range(1, len(pts)):
        dx = pts[i][0] - pts[i - 1][0]
        dy = pts[i][1] - pts[i - 1][1]
        cum.append(cum[-1] + math.hypot(dx, dy))
    total = cum[-1]

    if total < 1e-6:
        if alpha > 0.5:
            _put_uv(cv, uv[0], ch, color, cx, cy, sx, sy)
        return

    if closed:
        count = max(3, int(round(total / spacing)))
        step = total / count
        targets = [i * step for i in range(count)]
    else:
        count = max(1, int(round(total / spacing)))
        step = total / count
        targets = [i * step for i in range(count + 1)]

    seg = 1
    for idx, tpos in enumerate(targets):
        if not _keep(idx, alpha):
            continue
        while seg < len(cum) - 1 and cum[seg] < tpos:
            seg += 1
        t0, t1 = cum[seg - 1], cum[seg]
        f = 0.0 if t1 - t0 < 1e-9 else (tpos - t0) / (t1 - t0)
        x = pts[seg - 1][0] + (pts[seg][0] - pts[seg - 1][0]) * f
        y = pts[seg - 1][1] + (pts[seg][1] - pts[seg - 1][1]) * f
        u = uv[seg - 1][0] + (uv[seg][0] - uv[seg - 1][0]) * f
        v = uv[seg - 1][1] + (uv[seg][1] - uv[seg - 1][1]) * f
        cv.put(x, y, ch, color(u, v) if callable(color) else color)


def _put_uv(cv, p, ch, color, cx, cy, sx, sy):
    u, v = p
    cv.put(cx + u * sx, cy + v * sy, ch, color(u, v) if callable(color) else color)


def _char_width(ch):
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _fit_text(text, max_width):
    """按显示宽度截断过长文字, 避免窄终端溢出。"""
    if max_width <= 0:
        return ""
    if _disp_width(text) <= max_width:
        return text
    if max_width == 1:
        return "."
    out = []
    w = 0
    limit = max_width - 1
    for ch in text:
        cw = _char_width(ch)
        if w + cw > limit:
            break
        out.append(ch)
        w += cw
    out.append("…")
    return "".join(out)


def draw_text(cv, row, text, color):
    """按显示宽度居中放一行字 (中文占两格, 逐格推进列坐标)。"""
    text = _fit_text(text, cv.w)
    col = max(0, (cv.w - _disp_width(text)) // 2)
    for ch in text:
        cw = _char_width(ch)
        if col + cw > cv.w:
            break
        cv.put(col, row, ch, color)
        col += cw


def draw_rule(cv, row, color, dim_color=None):
    """底部信息区上方的细横线, 两端轻微渐隐。"""
    w = max(11, min(33, int(cv.w * 0.26)))
    x0 = (cv.w - w) // 2
    fade = min(3, w // 4)
    for i in range(w):
        if dim_color is not None and (i < fade or i >= w - fade):
            c = dim_color
            ch = "╌" if (i == 0 or i == w - 1) else "─"
        else:
            c = color
            ch = "─"
        cv.put(x0 + i, row, ch, c)


def draw_segment(cv, p0, p1, ch, color, cx, cy, sx, sy):
    """把一小段线按格子逐格填满 (用来画 / 这种斜杠)。"""
    x0, y0 = cx + p0[0] * sx, cy + p0[1] * sy
    x1, y1 = cx + p1[0] * sx, cy + p1[1] * sy
    dx, dy = x1 - x0, y1 - y0
    steps = int(math.ceil(max(abs(dx), abs(dy))))
    if steps <= 0:
        cv.put(x0, y0, ch, color)
        return
    for i in range(steps + 1):
        f = i / steps
        cv.put(x0 + dx * f, y0 + dy * f, ch, color)


# ============================ 表情 / 动作状态 ============================

EXPRESSIONS = {
    "calm":     dict(eyes="open", mouth="smile", blush=False, caption="( • ᴗ • )"),
    "happy":    dict(eyes="arc",  mouth="wide",  blush=True,  caption="( ^ o ^ )"),
    "cat":      dict(eyes="open", mouth="wavy",  blush=True,  caption="( . w . )"),
    "surprise": dict(eyes="wide", mouth="ring",  blush=False, caption="( o _ o )"),
    "wink":     dict(eyes="wink", mouth="smile", blush=True,  caption="( . _ - )"),
    "sleepy":   dict(eyes="line", mouth="flat",  blush=False, caption="( - _ - )"),
}

PALETTE = {
    "title": (235, 246, 255),
    "accent": (101, 236, 204),
    "secondary": (188, 175, 255),
    "warning": (255, 170, 115),
    "eye": (148, 249, 222),
    "mouth": (255, 167, 164),
    "blush": (255, 138, 163),
    "sparkle": (255, 215, 130),
    "wave_low": (105, 224, 208),     # 音浪底部薄荷色
    "wave_mid": (255, 215, 130),     # 音浪中段暖金色
    "wave_peak": (255, 135, 185),    # 音浪峰值粉金色
    "caption": (147, 170, 192),
    "rule": (68, 95, 111),
    "rule_dim": (48, 56, 88),
    "status": (181, 248, 230),
    "hint": (193, 209, 222),
    "ring": (96, 140, 210),          # 思考圆环
    "spinner": (255, 245, 215),      # 环里转动的条
    "spinner_tail": (150, 180, 230), # 转动条尾部
    "spinner_hot": (255, 215, 130),  # 条的尖端
    "progress": (98, 237, 203),     # 播放进度条已播部分
    "progress_head": (255, 245, 215),# 播放进度条当前指针
    "progress_paused": (112, 148, 156),  # 暂停时进度条 (偏冷)
    "progress_empty": (64, 76, 110), # 进度条未播部分
}

# 底部信息区
DEFAULT_STATUS = "准备就绪"
HINT_TEXT = "[Enter] 开始对话   [C] 清空记忆   [Q] 退出"
STATUS_MAX = 40               # 状态文字最长字符数 (中文占两格, 再多会挤)
WAVE_BARS = 32                # 音浪柱数量
BAR_WIDTH = 3                 # 单根柱子最宽 3 格 (窄终端自动收窄)
BAR_GAP = 1                   # 柱子之间的间隔
SPINNER_PERIOD = 2.0          # 圆环转一圈的秒数
SPINNER_ROW_MAX = 3.0         # 圆环竖半径上限 (行)


def _disp_width(text):
    """显示宽度: 中文 / 全角字符在终端里占两格。"""
    return sum(_char_width(ch) for ch in text)


def _glow(color, t, amp=0.16, speed=1.5):
    """让文字颜色轻微呼吸, 像"活着"的状态灯。"""
    f = 1.0 - amp + amp * (0.5 + 0.5 * math.sin(t * speed))
    return (
        min(255, int(color[0] * f)),
        min(255, int(color[1] * f)),
        min(255, int(color[2] * f)),
    )


class Morph:
    """两个取值之间的淡出 / 淡入切换。"""

    def __init__(self, value, dur=0.34):
        self.cur = value
        self.prev = value
        self.dur = dur
        self.p = 1.0

    def set(self, value):
        if value == self.cur:
            return
        self.prev = self.cur
        self.cur = value
        self.p = 0.0

    def update(self, dt):
        if self.p < 1.0:
            self.p = min(1.0, self.p + dt / self.dur)

    def layers(self):
        if self.p >= 1.0:
            return [(self.cur, 1.0)]
        out = []
        a_out = max(0.0, 1.0 - self.p * 2.0)
        a_in = max(0.0, self.p * 2.0 - 1.0)
        if a_out > 0.02:
            out.append((self.prev, a_out))
        if a_in > 0.02:
            out.append((self.cur, a_in))
        return out


class State:
    def __init__(self):
        self.t = 0.0
        self.expr_name = "calm"
        self.external_control = False     # True 时由外部 (语音助手) 控制表情, 不再随机变化
        self.dialogue = {}
        self.status = DEFAULT_STATUS      # 底部状态栏文字
        self.waveform = [0.0] * WAVE_BARS  # 最近一段音量, 由外部控制文件推入
        self.spinner = False              # 思考中: 音浪带换成转动圆环
        self.show_hint = False            # 是否显示底部按键提示 (被主程序托管时才有意义)
        self.hint = HINT_TEXT             # 底部按键提示文字, 外部可换
        self.progress = None              # 播放进度 {"position","duration","paused"}
        self.quit = False                 # 外部要求正常退出 (托管模式)
        self.mouth = Morph("smile")
        self.expr_timer = random.uniform(3.5, 5.5)

        self.blinking = False
        self.blink_t = 0.0
        self.blink_dur = 0.22
        self.closed = 0.0
        self.blink_wait = random.uniform(1.2, 3.0)
        self.double_blink = False
        self.pop = 0.0            # 换表情时的小弹跳 (1 → 0)

    @property
    def expr(self):
        return EXPRESSIONS[self.expr_name]

    def blink(self):
        if not self.blinking:
            self.blinking = True
            self.blink_t = 0.0

    def next_expression(self):
        names = [n for n in EXPRESSIONS if n != self.expr_name]
        # 有一点倾向回到 calm, 节奏更像"发呆"
        if random.random() < 0.35:
            names = ["calm"]
        self.expr_name = random.choice(names)
        self.mouth.set(self.expr["mouth"])
        self.pop = 1.0
        self.blink()          # 换表情时顺势眨一下, 眼睛的突变就不显眼了

    def update(self, dt):
        self.t += dt
        self.mouth.update(dt)
        if self.pop > 0.0:
            self.pop = max(0.0, self.pop - dt * 2.5)

        if not self.external_control:
            self.expr_timer -= dt
            if self.expr_timer <= 0:
                self.next_expression()
                self.expr_timer = random.uniform(3.5, 6.5)

        if self.blinking:
            self.blink_t += dt
            p = min(1.0, self.blink_t / self.blink_dur)
            self.closed = math.sin(math.pi * p) ** 0.55
            if p >= 1.0:
                self.blinking = False
                self.closed = 0.0
                if self.double_blink:
                    self.double_blink = False
                    self.blink_wait = 0.12
                else:
                    self.blink_wait = random.uniform(2.2, 6.0)
        else:
            self.blink_wait -= dt
            if self.blink_wait <= 0:
                self.double_blink = random.random() < 0.18
                self.blink()


# ============================ 造型绘制 ============================

# 布局参数 (uv 坐标: 原点在表情中心, 向下为 +v)
EYE_X, EYE_Y = 0.37, -0.19
MOUTH_Y = 0.13
BLUSH_X, BLUSH_Y = 0.44, 0.10


def draw_blush(cv, cx, cy, sx, sy):
    for side in (-1, 1):
        u0 = side * BLUSH_X
        draw_segment(cv,
                     (u0 - 0.042, BLUSH_Y),
                     (u0 + 0.042, BLUSH_Y),
                     "/", PALETTE["blush"], cx, cy, sx, sy)


def draw_eyes(cv, kind, closed, cx, cy, sx, sy):
    eye_x, eye_y = EYE_X, EYE_Y
    for side in (-1, 1):
        k = kind
        if kind == "wink":
            k = "line" if side < 0 else "open"
        u0 = side * eye_x

        if k in ("open", "wide"):
            ru = 0.130 if k == "open" else 0.158
            rv = ru * sx / (2.0 * sy)        # 屏幕上看起来是正圆
            open_f = 1.0 - closed
            if open_f < 0.30:
                # 闭眼: 一条线
                line = [(u0 - 0.135, eye_y), (u0 + 0.135, eye_y)]
                draw_path(cv, line, "-", PALETTE["eye"], cx, cy, sx, sy,
                          spacing=1.0)
            else:
                # 眼睛画成点阵圆圈
                ring = []
                m = 64
                for i in range(m):
                    a = 2 * math.pi * i / m
                    ring.append((u0 + ru * math.cos(a),
                                 eye_y + rv * open_f * math.sin(a)))
                draw_path(cv, ring, "•", PALETTE["eye"], cx, cy, sx, sy,
                          spacing=0.85, closed=True)
        elif k == "line":
            line = [(u0 - 0.135, eye_y), (u0 + 0.135, eye_y)]
            draw_path(cv, line, "-", PALETTE["eye"], cx, cy, sx, sy, spacing=1.0)
        else:  # arc: 向上弯的笑眼  ^  ^
            n = 44
            pts = []
            for i in range(n + 1):
                x = -0.12 + 0.24 * i / n
                y = eye_y + 0.06 - 0.13 * (1.0 - (x / 0.12) ** 2)
                pts.append((u0 + x, y))
            draw_path(cv, pts, "•", PALETTE["eye"], cx, cy, sx, sy, spacing=0.9)


def mouth_curve(kind, n=64):
    """返回嘴巴的 (u, v) 采样点和字符。"""
    if kind == "smile":
        half, depth = 0.26, 0.19
        return [(-half + 2 * half * i / n,
                 MOUTH_Y + depth * (1 - ((-half + 2 * half * i / n) / half) ** 2))
                for i in range(n + 1)], "."
    if kind == "wide":
        half, depth = 0.30, 0.22
        return [(-half + 2 * half * i / n,
                 MOUTH_Y - 0.02 + depth * (1 - ((-half + 2 * half * i / n) / half) ** 2))
                for i in range(n + 1)], "."
    if kind == "flat":
        return [(-0.15 + 0.30 * i / n, MOUTH_Y + 0.04) for i in range(n + 1)], "-"
    if kind == "wavy":
        half = 0.22
        pts = []
        for i in range(n + 1):
            x = -half + 2 * half * i / n
            y = MOUTH_Y + 0.01 + 0.15 * abs(math.sin(math.pi * x / half)) ** 0.85
            pts.append((x, y))
        return pts, "."
    return [], "."


def draw_mouth(cv, kind, alpha, cx, cy, sx, sy):
    if kind == "ring":
        ru = 0.12
        rv = ru * sx / (2.0 * sy)
        ring = []
        m = 72
        for i in range(m):
            a = 2 * math.pi * i / m
            ring.append((ru * math.cos(a), MOUTH_Y + 0.02 + rv * math.sin(a)))
        draw_path(cv, ring, "•", PALETTE["mouth"], cx, cy, sx, sy,
                  spacing=1.0, closed=True, alpha=alpha)
        return
    pts, ch = mouth_curve(kind)
    if not pts:
        return
    draw_path(cv, pts, "•" if ch == "." else ch, PALETTE["mouth"], cx, cy, sx, sy,
              spacing=0.85, alpha=alpha)


def draw_sparkles(cv, t, cx, cy, sx, sy, limit_row):
    for i in range(5):
        a = t * (0.55 + 0.13 * i) + i * 1.35
        ru = 0.78 + 0.03 * math.sin(t * 1.3 + i * 1.9)
        rv = 0.46 + 0.03 * math.sin(t * 0.9 + i * 2.4)
        u = ru * math.cos(a)
        v = 0.05 + rv * math.sin(a)
        tw = 0.5 + 0.5 * math.sin(t * 3.1 + i * 2.0)
        if tw < 0.30:
            continue
        row = int(cy + v * sy + 0.5)
        if row >= limit_row or row < (1 if cv.h < 22 else 3):
            continue          # 别挡住底下的字幕
        glow = 0.45 + 0.55 * tw
        col = (
            min(255, int(PALETTE["sparkle"][0] * glow)),
            min(255, int(PALETTE["sparkle"][1] * glow)),
            min(255, int(PALETTE["sparkle"][2] * glow)),
        )
        x = int(cx + u * sx + 0.5)
        if 0 <= x < cv.w and 0 <= row < cv.h and cv.ch[row][x] == " ":
            cv.put(x, row, "✦" if tw > 0.62 else "·", col)


# ============================ 组帧 ============================


def _lerp_color(c0, c1, t):
    t = max(0.0, min(1.0, t))
    return (
        int(c0[0] + (c1[0] - c0[0]) * t),
        int(c0[1] + (c1[1] - c0[1]) * t),
        int(c0[2] + (c1[2] - c0[2]) * t),
    )


def _wave_color(ratio):
    if ratio < 0.55:
        return _lerp_color(PALETTE["wave_low"], PALETTE["wave_mid"], ratio / 0.55)
    return _lerp_color(PALETTE["wave_mid"], PALETTE["wave_peak"], (ratio - 0.55) / 0.45)


def draw_waveform(cv, levels, base_row, max_rows):
    """在 base_row 上向上画固定 32 格音浪, 最高 max_rows 行。全 0 时不画。

    纵向带密度与色彩渐变: 底部柔和, 顶部随能量亮起。
    每根柱子的 x 坐标只由画布宽度决定, 不会随数据变化左右漂移。
    """
    if max_rows <= 0:
        return

    bars = [0.0] * WAVE_BARS
    for i, value in enumerate(levels[:WAVE_BARS]):
        try:
            bars[i] = max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            bars[i] = 0.0
    if max(bars) <= 0.0:
        return

    # 槽宽 / 间隔只跟画布宽度有关, 与数据无关
    # 宽终端: 柱宽 3 + 间隔 1; 窄终端先收窄柱子, 再收掉间隔, 尽量保住 32 根
    slot, gap = 1, 0
    for gap in (BAR_GAP, 0):
        slot = min(BAR_WIDTH, max(1, (cv.w - 2 + gap) // WAVE_BARS - gap))
        if WAVE_BARS * (slot + gap) - gap <= cv.w:
            break
    step = slot + gap
    visible = min(WAVE_BARS, max(1, cv.w // step))
    total_width = visible * step - gap
    start_x = (cv.w - total_width) // 2

    # 纵向字符梯度: 底部细点 -> 中段横线/星号 -> 峰值实心点阵
    body_chars = ".:-=+*#%"
    for i, level in enumerate(bars[:visible]):
        if level <= 0.0:          # 没音量就不占格子, 免得擦掉星星
            continue
        exact_rows = 1.0 + level * (max_rows - 1) if max_rows > 1 else 1.0
        rows = max(1, min(max_rows, int(math.ceil(exact_rows - 1e-6))))
        x = start_x + i * step
        for j in range(rows):
            y = base_row - j
            if not (0 <= y < cv.h):
                continue
            height_ratio = (j + 1) / max(1, max_rows)
            energy = max(level, height_ratio * level)
            if j == rows - 1 and level >= 0.72:
                ch = "@"
            elif j == rows - 1:
                idx = min(len(body_chars) - 1, max(0, int(level * (len(body_chars) - 1))))
                ch = body_chars[idx]
            else:
                idx = min(len(body_chars) - 1, max(1, int(height_ratio * (len(body_chars) - 1))))
                ch = body_chars[idx]
            col = _wave_color(min(1.0, energy))
            for dx in range(slot):
                cv.put(x + dx, y, ch, col)


def draw_spinner(cv, t, top_row, bottom_row):
    """思考中: 一个中空的点阵圆环, 里面一根带尾迹的指针匀速转动。

    圆环只占字幕和分隔线之间的那条带子, 不会碰到脸。
    """
    rows = bottom_row - top_row + 1
    if rows < 3:
        return

    cx = (cv.w - 1) * 0.5
    cy = (top_row + bottom_row) * 0.5

    # 终端字符高约是宽的两倍, 竖半径取横半径的一半, 屏幕上才是个圆
    r_row = max(1.4, min(rows * 0.5 - 0.4, SPINNER_ROW_MAX))
    r_col = min(r_row * 2.0, (cv.w - 4) * 0.5)

    # 1. 环: 一圈点, 中间是空的 (只算四分之一再四向镜像, 上下左右严格对称)
    q = max(8, int(r_col * 3))
    ring_col = _glow(PALETTE["ring"], t, amp=0.14, speed=2.2)
    for i in range(q + 1):
        a = (math.pi * 0.5) * i / q
        dx = r_col * math.cos(a)
        dy = r_row * math.sin(a)
        for mx in (-1, 1):
            for my in (-1, 1):
                cv.put(cx + mx * dx, cy + my * dy, ".", ring_col)

    # 2. 条: 一根过圆心的直径, 从尾端到尖端渐亮
    a = t * (2.0 * math.pi / SPINNER_PERIOD)
    ux = r_col * math.cos(a)
    uy = r_row * math.sin(a)
    steps = max(3, int(2.0 * math.hypot(ux, uy)))
    for i in range(steps + 1):
        frac = i / steps
        f = -0.70 + 1.40 * frac
        if frac < 0.35:
            ch, col = ":", PALETTE["spinner_tail"]
        elif frac < 0.72:
            ch, col = "+", PALETTE["spinner"]
        else:
            ch, col = "#", PALETTE["spinner"]
        cv.put(cx + ux * f, cy + uy * f, ch, col)

    # 3. 条的尖端点亮一下, 转向一眼看得出来
    cv.put(cx + ux * 0.70, cy + uy * 0.70, "@", PALETTE["spinner_hot"])


def _clock(seconds):
    """秒数 → mm:ss (向下取整, 和播放器习惯一致)。"""
    seconds = max(0, int(seconds))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def draw_progress(cv, progress, top_row, bottom_row):
    """播放进度: 一条居中的 [######>-------] 加 00:06 / 00:12 (暂停时带 ||)。"""
    rows = bottom_row - top_row + 1
    if rows < 1:
        return

    try:
        duration = max(0.0, float(progress.get("duration", 0.0)))
        position = max(0.0, float(progress.get("position", 0.0)))
        paused = bool(progress.get("paused", False))
    except (TypeError, ValueError, AttributeError):
        return

    if duration > 0.0:
        position = min(position, duration)
        ratio = position / duration
    else:
        ratio = 0.0

    width = max(9, min(46, cv.w - 12))
    width = min(width, max(9, cv.w - 2))
    inner = max(1, width - 2)
    filled = max(0, min(inner, int(round(ratio * inner))))
    x0 = (cv.w - width) // 2

    bar_row = bottom_row - 1 if rows >= 2 else bottom_row
    if bar_row < top_row:
        bar_row = top_row

    fill_color = PALETTE["progress_paused"] if paused else PALETTE["progress"]
    head_color = PALETTE["progress_paused"] if paused else PALETTE["progress_head"]
    cv.put(x0, bar_row, "╶", PALETTE["rule"])
    for i in range(inner):
        if i < filled - 1:
            cv.put(x0 + 1 + i, bar_row, "━", fill_color)
        elif i == filled - 1 and filled > 0:
            head_ch = "┃" if paused else "●"
            cv.put(x0 + 1 + i, bar_row, head_ch, head_color)
        else:
            cv.put(x0 + 1 + i, bar_row, "─", PALETTE["progress_empty"])
    cv.put(x0 + width - 1, bar_row, "╴", PALETTE["rule"])

    if rows >= 2 and bottom_row > bar_row:
        prefix = "|| " if paused else ""
        text = f"{prefix}{_clock(position)} / {_clock(duration)}"
        draw_text(cv, bottom_row, text, PALETTE["status"])


def _clean(text):
    """按单行显示模型输出，剔除控制符、零宽字符和终端转义。"""
    text = " ".join(str(text).split())
    return "".join(c for c in text if unicodedata.category(c)[0] not in "CM")


def _label(cv, x, row, text, color, width=None):
    limit = cv.w - x if width is None else width
    for ch in _fit_text(text, limit):
        cv.put(x, row, ch, PALETTE[color])
        x += _char_width(ch)
    return x


def _header(cv, row, left, width, data):
    model = _clean(data.get("model", "gemma3:1b"))
    model = "Gemma 3 1B" if model == "gemma3:1b" else model
    memory = f"记忆 {data.get('turns', 0)}/{data.get('limit', 10)}"
    right = _clean(memory if width >= 31 else "本地")
    end = left + width
    x = _label(cv, left, row, "● ", "accent")
    x = _label(cv, x, row, "本地语音助手" if width >= 31 else "语音助手", "title")
    if end - x >= _disp_width(right) + _disp_width(model) + 9:
        _label(cv, x, row, "   /   " + model, "caption")
    _label(cv, end - _disp_width(right), row, right, "secondary")


def _shortcuts(cv, row, hint):
    hint = _clean(hint)
    keys = re.findall(r"\[([^]]+)\]\s*([^\[]+)", hint)
    if not keys:
        draw_text(cv, row, hint, PALETTE["hint"])
        return
    short = {"开始对话": "开始", "清空记忆": "清空", "说完了": "发送",
             "结束录音": "发送", "再试一次": "重试"}
    for compact in range(4):
        parts = []
        for key, title in keys:
            title, key = title.strip(), key.strip()
            if compact:
                title = short.get(title, title)
            if compact >= 2:
                key = {"Enter": "回车", "Space": "空格"}.get(key, key)
            if compact == 3 and key in ("C", "Q"):
                title = ""
            parts.append(("[" + key + "]" if compact < 2 else key, title))
        gap = "   " if not compact else " "
        pad = " " if compact < 2 else ""
        size = sum(_disp_width(k + pad + v) for k, v in parts) + len(gap) * (len(parts) - 1)
        if size <= cv.w - 1:
            break
    x = max(0, (cv.w - size) // 2)
    for key, title in parts:
        x = _label(cv, x, row, key, "accent")
        x = _label(cv, x, row, pad + title, "hint") + len(gap)


def _conversation(cv, st, top, bottom, left, width):
    question = _clean(st.dialogue.get("question", ""))
    answer = _clean(st.dialogue.get("answer", ""))
    if not question:
        if st.progress is not None or st.status.startswith("正在关闭"):
            return
        if st.status.startswith("正在聆听"):
            line = "说完再按一次 Enter，我就开始回答。"
        elif st.status.startswith("提示"):
            line = "检查设备后按 Enter 重试，或运行助手自检。"
        elif st.spinner:
            line = "正在把语音转成文字…"
        else:
            line = "按 Enter 开始录音，再按一次发送。"
        if _disp_width(line) > cv.w - 2 and bottom > top:
            half = _fit_text(line, cv.w - 2).removesuffix("…")
            row = (top + bottom - 1) // 2
            draw_text(cv, row, half, PALETTE["hint"])
            draw_text(cv, row + 1, line[len(half):], PALETTE["hint"])
        else:
            draw_text(cv, (top + bottom) // 2, line, PALETTE["hint"])
        return
    indent = 6
    _label(cv, left, top, "你", "secondary")
    _label(cv, left + indent, top, question, "title", width - indent)
    row = top + (2 if bottom - top >= 3 else 1)
    _label(cv, left, row, "助手", "accent")
    remaining = answer or "…"
    for y in range(row, bottom + 1):
        available = width - indent
        part = _fit_text(remaining, available)
        if y < bottom and remaining != part:
            part = part.removesuffix("…")
        _label(cv, left + indent, y, part, "hint", available)
        remaining = remaining[len(part):]
        if not remaining:
            break


def draw_scene(st, w, h):
    cv = Canvas(w, h)
    t = st.t
    has_hint = bool(st.show_hint and st.hint)
    compact = h < 22
    width = max(10, min(w - (4 if w < 50 else 8), 92))
    left = (w - width) // 2
    header_row = 0 if compact else 1
    hint_row = h - (1 if compact else 2)
    body_end = hint_row - 2 if has_hint else h - 1
    panel_rows = 0 if h < 16 else (2 if compact else (4 if h < 30 else 5))
    panel_top = body_end - panel_rows + 1
    status_row = panel_top - (2 if compact else 3)
    band_size = 2 if compact else (3 if h < 28 else 4)
    face_top = header_row + (1 if compact else 2)
    face_end = status_row - band_size - 1
    face_h = max(3, face_end - face_top + 1)
    base_sx = min(w * 0.57, face_h * 2.34)
    base_sy = base_sx * SY
    base_cy = face_top + (face_h - 1) * 0.47
    cx = (w - 1) * 0.5

    # 整体缩放: 呼吸 + 换表情时的弹一下
    scale = 1.0 + 0.018 * math.sin(t * 1.7)
    if st.pop > 0.0:
        scale += 0.05 * st.pop * math.sin(st.pop * math.pi * 3.0)
    sx = base_sx * scale
    sy = base_sy * scale
    cy = base_cy + 0.03 * base_sy * math.sin(t * 1.15)

    # 1. 腮红
    if st.expr["blush"]:
        draw_blush(cv, cx, cy, sx, sy)

    # 2. 眼睛
    draw_eyes(cv, st.expr["eyes"], st.closed, cx, cy, sx, sy)

    # 3. 嘴巴 (换表情时淡出再淡入)
    for kind, alpha in st.mouth.layers():
        draw_mouth(cv, kind, alpha, cx, cy, sx, sy)

    draw_sparkles(cv, t, cx, cy, sx, sy, face_end + 1)
    _header(cv, header_row, left, width, st.dialogue)
    if not compact:
        _label(cv, left, header_row + 1, "─" * width, "rule")

    band_top, band_bottom = face_end + 1, status_row - 1
    if st.spinner and band_size >= 3:
        draw_spinner(cv, t, band_top, band_bottom)
    elif st.progress is not None:
        draw_progress(cv, st.progress, band_top, band_bottom)
    elif any(st.waveform):
        draw_waveform(cv, st.waveform, band_bottom, band_size)
    elif not compact and not st.status.startswith("正在聆听"):
        draw_text(cv, band_top + 1, st.expr["caption"], PALETTE["caption"])

    status = _clean(st.status)
    if st.spinner and compact:
        status += "." * (1 + int(t * 3) % 3)
    warning = status.startswith(("提示", "没有", "已暂停"))
    color = PALETTE["warning" if warning else "status"]
    draw_text(cv, status_row, status, _glow(color, t, amp=0.06))
    if panel_rows:
        _label(cv, left, panel_top - 1, "─" * width, "rule")
        _conversation(cv, st, panel_top, body_end, left, width)
    if has_hint:
        _shortcuts(cv, hint_row, st.hint)

    return cv


# ============================ 终端 / 主循环 ============================


def term_size():
    sz = shutil.get_terminal_size((100, 34))
    w = max(24, sz.columns - 1)
    h = max(10, sz.lines - 1)
    return w, h


def key_pressed():
    """非阻塞检测 q / Esc, 用来退出。"""
    if os.name == "nt":
        import msvcrt
        hit = False
        while msvcrt.kbhit():
            k = msvcrt.getch()
            if k in (b"q", b"Q", b"\x1b", b"\x03"):
                hit = True
        return hit
    if not sys.stdin or not sys.stdin.isatty():
        return False
    import select
    try:
        dr, _, _ = select.select([sys.stdin], [], [], 0)
    except (OSError, ValueError):
        return False
    if dr:
        ch = sys.stdin.read(1)
        return ch.lower() in ("q", "\x03", "\x1b")
    return False


def enable_ansi():
    if os.name == "nt":
        os.system("")          # 让老版本 Windows 控制台也认 ANSI
        try:
            import ctypes
            k = ctypes.windll.kernel32
            h = k.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            if k.GetConsoleMode(h, ctypes.byref(mode)):
                k.SetConsoleMode(h, mode.value | 0x0004)   # ENABLE_VIRTUAL_TERMINAL_PROCESSING
        except Exception:
            pass


def _file_sig(path_obj):
    st = path_obj.stat()
    return (st.st_mtime_ns, st.st_size)


def read_external_expression(path, state, cache=None):
    """读外部控制文件里的 JSON: {"expression": ..., "waveform": [...]}。

    文件未变化、不存在、写到一半或内容不合法时保持原样, 避免每帧重复读盘与解析。
    """
    if not path:
        return
    control_path = Path(path)
    try:
        if not control_path.exists():
            return
        sig = _file_sig(control_path)
        if cache is not None and cache.get("control") == sig:
            return
        data = json.loads(control_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return
        if cache is not None:
            cache["control"] = sig

        expression = data.get("expression")
        if expression in EXPRESSIONS and expression != state.expr_name:
            state.expr_name = expression
            state.mouth.set(state.expr["mouth"])
            state.pop = 1.0
            state.blink()

        waveform = data.get("waveform")
        if isinstance(waveform, list):
            state.waveform = [
                max(0.0, min(1.0, float(x))) for x in waveform[:WAVE_BARS]
            ]

        spinner = data.get("spinner")
        if isinstance(spinner, bool):
            state.spinner = spinner

        if isinstance(data.get("dialogue"), dict):
            state.dialogue = data["dialogue"]

        if "hint" in data:
            hint = data.get("hint")
            if hint is None:
                state.hint = ""
            elif isinstance(hint, str):
                state.hint = " ".join(hint.split())
            state.show_hint = bool(state.hint)

        if "progress" in data:
            progress = data.get("progress")
            if progress is None:
                state.progress = None
            elif isinstance(progress, dict):
                try:
                    state.progress = {
                        "position": max(0.0, float(progress.get("position", 0.0))),
                        "duration": max(0.0, float(progress.get("duration", 0.0))),
                        "paused": bool(progress.get("paused", False)),
                    }
                except (TypeError, ValueError):
                    pass

        if data.get("quit") is True:
            state.quit = True
    except (OSError, ValueError, TypeError):
        pass


def read_external_status(path, state, cache=None):
    """读外部状态文件, 有变化就换字幕。文件未变化 / 空文件 / 读不到就保持原样。"""
    if not path:
        return
    status_path = Path(path)
    try:
        if not status_path.exists():
            return
        sig = _file_sig(status_path)
        if cache is not None and cache.get("status") == sig:
            return
        status = status_path.read_text(encoding="utf-8").strip()
        if cache is not None:
            cache["status"] = sig
        if not status or status == state.status:
            return
        state.status = _clean(status)[:STATUS_MAX]
    except OSError:
        pass


def main():
    ap = argparse.ArgumentParser(description="终端里的动态点阵颜文字")
    ap.add_argument("--fps", type=float, default=24.0, help="帧率, 默认 24")
    ap.add_argument("--plain", action="store_true", help="关闭颜色")
    ap.add_argument("--once", action="store_true", help="只输出一帧纯文本")
    ap.add_argument("--width", type=int, default=0, help="--once 时的宽度")
    ap.add_argument("--height", type=int, default=0, help="--once 时的高度")
    ap.add_argument("--t", type=float, default=0.0, help="--once 时的动画时间")
    ap.add_argument("--expr", default="", help="--once 时指定表情: " + "/".join(EXPRESSIONS))
    ap.add_argument("--closed", type=float, default=0.0,
                    help="--once 时的闭眼程度 0~1")
    ap.add_argument("--status", default="", help="--once 时指定状态文字")
    ap.add_argument("--hint", action="store_true",
                    help="--once 时显示底部按键提示")
    ap.add_argument("--wave", default="",
                    help="--once 时的音浪 0~1, 逗号分隔")
    ap.add_argument("--spinner", action="store_true",
                    help="--once 时画思考圆环 (配合 --t 看转动)")
    ap.add_argument("--progress", default="",
                    help="--once 时的播放进度, 形如 4.25/12.8")
    ap.add_argument("--paused", action="store_true",
                    help="--once 时把进度条画成暂停样子")
    ap.add_argument("--hint-text", default="",
                    help="--once 时自定义底部按键提示")
    ap.add_argument("--seconds", type=float, default=0.0,
                    help="播放多少秒后自动退出, 0 表示一直播放")
    ap.add_argument(
        "--control-file",
        type=str,
        default="",
        help="外部表情控制文件",
    )
    ap.add_argument(
        "--status-file",
        type=str,
        default="",
        help="外部状态字幕文件",
    )
    ap.add_argument(
        "--controlled",
        action="store_true",
        help="由外部程序控制生命周期",
    )
    args = ap.parse_args()

    random.seed()

    if args.once:
        w = args.width or 100
        h = args.height or 30
        st = State()
        st.t = args.t
        if args.expr in EXPRESSIONS:
            st.expr_name = args.expr
        st.mouth.cur = st.mouth.prev = st.expr["mouth"]
        st.mouth.p = 1.0
        # 让画面处在"正常睁眼"状态
        st.blink_wait = 99.0
        st.closed = max(0.0, min(1.0, args.closed))
        if args.status:
            st.status = args.status[:STATUS_MAX]
        st.show_hint = args.hint
        st.spinner = args.spinner
        if args.hint_text:
            st.hint = args.hint_text
            st.show_hint = True
        if args.progress:
            try:
                pos_text, dur_text = args.progress.split("/")
                st.progress = {
                    "position": float(pos_text),
                    "duration": float(dur_text),
                    "paused": args.paused,
                }
            except ValueError:
                pass
        if args.wave:
            try:
                st.waveform = [
                    max(0.0, min(1.0, float(x)))
                    for x in args.wave.split(",")[:WAVE_BARS]
                ]
            except ValueError:
                pass
        print(draw_scene(st, w, h).text())
        return

    enable_ansi()
    color = (not args.plain) and sys.stdout.isatty()
    fps = max(5.0, min(60.0, args.fps))
    frame_dt = 1.0 / fps

    st = State()
    st.external_control = bool(args.control_file)
    st.show_hint = bool(args.controlled)
    start = time.perf_counter()
    last = start
    deadline = start + args.seconds if args.seconds > 0 else None

    out = sys.stdout
    control_path = Path(args.control_file) if args.control_file else None
    missing_since = None
    file_cache = {}
    try:
        out.write(ALT_ON + HIDE_CURSOR + CSI + "2J")
        out.flush()

        while True:
            now = time.perf_counter()
            if deadline is not None and now >= deadline:
                break
            dt = now - last
            last = now
            if dt > 0.25:
                dt = 0.25

            read_external_expression(args.control_file, st, file_cache)
            read_external_status(args.status_file, st, file_cache)

            if st.quit:
                break

            # 主程序没了 (控制文件消失), 别留一个空动画占着终端
            if control_path is not None:
                if control_path.exists():
                    missing_since = None
                elif missing_since is None:
                    missing_since = now
                elif now - missing_since > 2.0:
                    break

            st.update(dt)
            w, h = term_size()
            frame = draw_scene(st, w, h).render(color)
            if color:
                out.write(SYNC_START + frame + SYNC_END)
            else:
                out.write(frame)
            out.flush()

            if not args.controlled and key_pressed():
                break

            rest = frame_dt - (time.perf_counter() - now)
            if rest > 0:
                time.sleep(rest)

    except KeyboardInterrupt:
        pass
    finally:
        out.write(RESET + SHOW_CURSOR + ALT_OFF)
        out.flush()


if __name__ == "__main__":
    main()
