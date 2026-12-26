# -*- coding: utf-8 -*-
"""视觉模块 —— 把 dotface 点阵动画托管成一个子进程, 并提供实时控制的接口。

动画跑在自己的子进程里 (接管整个终端画面), 主程序通过两个小文件驱动它:

    control.json  {"expression": "cat", "waveform": [0.0, 0.23, ...]}
    status.txt    正在聆听...

表情和音浪合成一个 JSON 一次写完, 状态文字另走一个文件, 所以随时切换
都不会打断眨眼和呼吸。

用法:
    from visual import visual

    visual.start()
    visual.set_expression("cat")
    visual.set_status("正在聆听...")
    visual.set_waveform(levels)      # 录音时每块音频推一次
    visual.clear_waveform()
    visual.stop()

    也可以直接 import 函数:
    from visual import start, set_expression, set_status, stop
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from .dotface import DEFAULT_STATUS, EXPRESSIONS, STATUS_MAX, WAVE_BARS

__all__ = [
    "VisualController",
    "visual",
    "start",
    "set_expression",
    "set_status",
    "set_waveform",
    "clear_waveform",
    "set_spinner",
    "set_hint",
    "set_progress",
    "clear_progress",
    "stop",
    "is_running",
    "EXPRESSIONS",
    "DEFAULT_EXPRESSION",
    "DEFAULT_STATUS",
    "WAVE_BARS",
]

DOTFACE_SCRIPT = Path(__file__).with_name("dotface.py")
DEFAULT_EXPRESSION = "calm"


class VisualController:
    """管理 dotface 子进程: 启动 / 换表情 / 换状态 / 推音浪 / 停止。

    表情和音浪写在同一个 JSON 里, 子进程每帧读一次, 因此运行期间可以
    随意调用, 闪烁、眨眼、呼吸都不会被重置。
    """

    def __init__(self, expression=DEFAULT_EXPRESSION, status=DEFAULT_STATUS):
        self.process = None
        self.control_file = None
        self.status_file = None
        self.current_expression = expression
        self.current_status = status
        self.dialogue = {}
        self.waveform = [0.0] * WAVE_BARS
        self.spinner = False           # 思考中: 音浪带换成转动圆环
        self.hint = ""                 # 底部按键提示 (空字符串 = 不显示)
        self.progress = None           # 播放进度 {"position","duration","paused"}
        self.quit = False              # 请求子进程正常退出 (保留它的 finally 清理)
        self.wave_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._status_lock = threading.Lock()
        self._control_dir = None

    # ---------------- 生命周期 ----------------

    def start(self, expression=None, status=None):
        """启动动画子进程。重复调用不会起第二个进程。

        expression / status 不传时用上一次的值 (默认 calm / 等待交互)。
        """
        if expression is not None:
            self.current_expression = self._check_expression(expression)
        if status is not None:
            self.current_status = self._check_status(status)
        if self.is_running():
            return self.process

        # 上一次 stop() 可能留下了 quit / progress, 新进程要从干净状态开始
        self.quit = False
        self.progress = None

        self._open_control_files()
        try:
            self.process = subprocess.Popen([
                sys.executable, "-B", "-X", "utf8",
                str(DOTFACE_SCRIPT),
                "--controlled",
                "--control-file",
                str(self.control_file),
                "--status-file",
                str(self.status_file),
            ])
        except OSError as exc:
            self._close_control_files()
            raise RuntimeError("DotFace 启动失败") from exc

        time.sleep(0.3)
        if self.process.poll() is not None:
            code = self.process.returncode
            self.process = None
            self._close_control_files()
            raise RuntimeError(f"DotFace 启动失败 (退出码 {code})")
        return self.process

    def stop(self, timeout=2.0):
        """结束子进程并清掉控制文件。没启动过也安全。

        先写 quit 让 DotFace 自己从主循环退出来 (它的 finally 会把 ANSI 颜色、
        光标、备用屏幕恢复好); 等超时才 terminate, 最后才 kill。
        """
        process = self.process
        if process is not None and process.poll() is None:
            self.quit = True
            try:
                self._write_control()
            except OSError:
                pass
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        self.process = None
        self.quit = False
        self.progress = None
        self._close_control_files()

    def is_running(self):
        return (
            self.process is not None
            and self.process.poll() is None
        )

    # ---------------- 表情 / 状态 ----------------

    def set_expression(self, expression):
        """实时切换表情。必须在 EXPRESSIONS 里, 否则抛 ValueError。

        还没 start() 时只记住表情, 下次启动直接用它。
        """
        expression = self._check_expression(expression)
        self.current_expression = expression
        self._write_control()

    def set_status(self, status):
        """实时切换底部状态文字, 比如 "正在聆听..."。"""
        status = self._check_status(status)
        self.current_status = status
        if self.status_file is None:
            return
        with self._status_lock:
            try:
                self.status_file.write_text(status, encoding="utf-8")
            except OSError:
                pass

    # ---------------- 按键提示 / 播放进度 ----------------

    def set_dialogue(self, question, answer, turns, limit, model):
        """画面只保留最近问答的预览，不把对话正文写入运行日志。"""
        self.dialogue = {
            "question": question[:512], "answer": answer[:1024],
            "turns": turns, "limit": limit, "model": model,
        }
        self._write_control()

    def set_hint(self, hint):
        """底部按键提示, 传 None 或空字符串就隐藏。"""
        if hint is None:
            self.hint = ""
        else:
            self.hint = str(hint).replace("\n", " ").replace("\t", " ").strip()
        try:
            self._write_control()
        except OSError:
            pass

    def set_progress(self, position, duration, paused=False):
        """播放进度 (DotFace 画 [####----] 和 mm:ss / mm:ss)。"""
        try:
            position = max(0.0, float(position))
            duration = max(0.0, float(duration))
        except (TypeError, ValueError):
            return
        self.progress = {
            "position": position,
            "duration": duration,
            "paused": bool(paused),
        }
        try:
            self._write_control()
        except OSError:
            pass

    def clear_progress(self):
        self.progress = None
        try:
            self._write_control()
        except OSError:
            pass

    # ---------------- 音浪 ----------------

    def set_waveform(self, levels):
        """推一组 0..1 的音量值 (录音回调里高频调用)。

        只更新显示通道, 写文件失败不往外抛 —— 音浪是装饰, 不能影响录音。
        """
        values = [max(0.0, min(1.0, float(x))) for x in levels]
        with self.wave_lock:
            self.waveform = values
        try:
            self._write_control()
        except OSError:
            pass

    def clear_waveform(self):
        self.set_waveform([0.0] * WAVE_BARS)

    # ---------------- 思考圆环 ----------------

    def set_spinner(self, on):
        """思考中打开转动圆环, 传 False 关掉。

        和音浪共用同一条带子, 同一时间只显示其中一个。
        """
        self.spinner = bool(on)
        try:
            self._write_control()
        except OSError:
            pass

    # ---------------- 内部 ----------------

    @staticmethod
    def _check_expression(expression):
        if expression not in EXPRESSIONS:
            raise ValueError(
                f"Unknown expression: {expression}"
            )
        return expression

    @staticmethod
    def _check_status(status):
        if not isinstance(status, str):
            raise TypeError("status 必须是字符串")
        status = " ".join(status.split())
        if not status:
            raise ValueError("status 不能为空")
        return status[:STATUS_MAX]

    def _write_control(self):
        """把 表情 + 音浪 + 圆环 + 提示 + 进度 一次性写进 control.json

        子进程每帧都在读这个文件, Windows 上 os.replace() 偶尔会撞上读取
        (WinError 5 拒绝访问)。这里重试几次, 实在不行退化成直接覆盖写:
        DotFace 读到半截 JSON 会忽略这一帧, 下一帧就恢复了。
        """
        if self.control_file is None:
            return
        with self.wave_lock:
            waveform = list(self.waveform)
        payload = json.dumps({
            "expression": self.current_expression,
            "waveform": waveform,
            "spinner": self.spinner,
            "hint": self.hint,
            "progress": self.progress,
            "dialogue": self.dialogue,
            "quit": self.quit,
        }).encode("utf-8")

        # 录音回调 (推音浪) 和主线程 (换表情 / 进度) 可能同时写, 排个队
        with self._write_lock:
            tmp = self.control_file.with_name(self.control_file.name + ".tmp")
            for attempt in range(4):
                try:
                    tmp.write_bytes(payload)
                    os.replace(tmp, self.control_file)
                    return
                except OSError:
                    time.sleep(0.004 * (attempt + 1))
            try:
                self.control_file.write_bytes(payload)
            except OSError:
                pass

    def _open_control_files(self):
        self._control_dir = tempfile.mkdtemp(prefix="dotface_")
        base = Path(self._control_dir)
        self.control_file = base / "control.json"
        self.status_file = base / "status.txt"
        self._write_control()
        self.status_file.write_text(
            self.current_status, encoding="utf-8"
        )

    def _close_control_files(self):
        if self._control_dir:
            shutil.rmtree(self._control_dir, ignore_errors=True)
        self._control_dir = None
        self.control_file = None
        self.status_file = None


visual = VisualController()

start = visual.start
set_expression = visual.set_expression
set_status = visual.set_status
set_waveform = visual.set_waveform
clear_waveform = visual.clear_waveform
set_spinner = visual.set_spinner
set_hint = visual.set_hint
set_progress = visual.set_progress
clear_progress = visual.clear_progress
stop = visual.stop
is_running = visual.is_running
