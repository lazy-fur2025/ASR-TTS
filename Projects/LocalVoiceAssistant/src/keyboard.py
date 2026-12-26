import msvcrt
import threading
import time

from control import control

# 按了 Enter、轮到主循环去录音
start_recording = threading.Event()

_listener_thread = None
_listener_lock = threading.Lock()


def keyboard_loop():
    """每隔 20ms 看一眼键盘, 按当前状态解释这个键。

    所有按键 (Enter / Space / Esc / C / Q) 都由这一个线程处理,
    DotFace 只负责画, 不再读键盘。
    """
    while not control.shutdown.is_set():
        if not msvcrt.kbhit():
            time.sleep(0.02)
            continue

        key = msvcrt.getwch()

        # 方向键 / F 键之类: 一次按键会产生两个字符, 吞掉第二个
        if key in ("\x00", "\xe0"):
            msvcrt.getwch()
            continue

        state = control.state

        # Enter: 待机开始录音, 录音中结束录音
        if key in ("\r", "\n"):
            if state == "idle":
                start_recording.set()
            elif state == "listening":
                control.stop_recording.set()

        # Esc: 任何工作 / 播放阶段取消 (待机时不做事)
        elif key == "\x1b":
            if state not in ("idle", "exiting"):
                control.cancel()

        # Space: 播放中暂停 / 继续 (暂停时内部状态仍是 speaking)
        elif key == " ":
            if state == "speaking":
                if control.pause_playback.is_set():
                    control.pause_playback.clear()
                else:
                    control.pause_playback.set()

        # C: 待机时清空对话记忆
        elif key.lower() == "c":
            if state == "idle":
                control.clear_memory.set()

        # Q: 退出
        elif key.lower() == "q":
            control.exit()


def start_keyboard_listener():
    """启动全局键盘监听线程 (重复调用返回同一个线程)。"""
    global _listener_thread
    with _listener_lock:
        if _listener_thread is not None and _listener_thread.is_alive():
            return _listener_thread
        _listener_thread = threading.Thread(
            target=keyboard_loop,
            daemon=True,
            name="KeyboardListener",
        )
        _listener_thread.start()
        return _listener_thread


def stop_keyboard_listener(timeout=2.0):
    """等监听线程自己退 (control.shutdown 置位后 20ms 内会醒)。"""
    thread = _listener_thread
    if thread is None:
        return True
    thread.join(timeout=timeout)
    return not thread.is_alive()
