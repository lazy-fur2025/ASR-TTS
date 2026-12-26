import threading


class AssistantControl:
    """全局控制开关: 录音 / 推理 / 合成 / 播放 各线程共用一套信号。"""

    def __init__(self):
        self.stop_recording = threading.Event()   # 立刻结束当前录音 (留下已录到的)
        self.cancel_task = threading.Event()      # 取消整轮任务 (录音也不要了)
        self.pause_playback = threading.Event()   # 暂停播放
        self.clear_memory = threading.Event()     # 待机时按 C 清空对话记忆
        self.shutdown = threading.Event()         # 退出程序

        self._state = "idle"
        self._lock = threading.Lock()

    @property
    def state(self):
        with self._lock:
            return self._state

    def set_state(self, state):
        with self._lock:
            self._state = state

    @property
    def cancelled(self):
        """Esc 取消 或 Q 退出: 各阶段都该尽快收手。"""
        return self.cancel_task.is_set() or self.shutdown.is_set()

    def reset_task(self):
        """开始新一轮之前, 把上一轮留下的信号清干净。"""
        self.stop_recording.clear()
        self.cancel_task.clear()
        self.pause_playback.clear()

    def cancel(self):
        self.cancel_task.set()
        self.stop_recording.set()
        self.pause_playback.clear()

    def exit(self):
        self.shutdown.set()
        self.cancel()


control = AssistantControl()
