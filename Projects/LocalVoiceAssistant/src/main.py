import argparse
import contextlib
import io
import logging
import sys
import tempfile
import threading
import time
from pathlib import Path

import sounddevice as sd
from asr import record_audio, recognize
from config import ASR_DEVICE, ASR_SAMPLE, LLM_MODEL, LOG_DIR, RECORD_LIMIT
from control import control
from keyboard import start_keyboard_listener, start_recording, stop_keyboard_listener
from llm import clear_history, commit_turn, generate_reply, history, MAX_HISTORY
from startup import check_environment, local_service
from visual import visual
from tts import play_audio, prewarm, stop_synthesis, synthesize

logger = logging.getLogger("LocalAssistant")

# ============================ 状态文字 ============================

STATUS_IDLE = "准备就绪"
STATUS_LISTENING = "正在聆听"
STATUS_RECOGNIZING = "正在识别"
STATUS_THINKING = "正在思考"
STATUS_GENERATING = "正在合成语音"
STATUS_SPEAKING = "正在回答"
STATUS_PAUSED = "已暂停"
STATUS_CANCELLING = "已取消"
STATUS_EXITING = "正在关闭"

HINT_IDLE = "[Enter] 开始对话   [C] 清空记忆   [Q] 退出"
HINT_LISTENING = "[Enter] 说完了   [Esc] 取消   [Q] 退出"
HINT_WORKING = "[Esc] 取消   [Q] 退出"
HINT_SPEAKING = "[Space] 暂停   [Esc] 停止   [Q] 退出"
HINT_PAUSED = "[Space] 继续   [Esc] 停止   [Q] 退出"
HINT_ERROR = "[Enter] 重试   [C] 清空记忆   [Q] 退出"


# ============================ 小工具 ============================


def _fmt_clock(seconds):
    """秒数 → m:ss。"""
    seconds = max(0, int(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


def _sleep(seconds):
    """可被 Q 提前打断的 sleep。"""
    end = time.perf_counter() + max(0.0, seconds)
    while time.perf_counter() < end:
        if control.shutdown.is_set():
            return
        time.sleep(min(0.05, max(0.0, end - time.perf_counter())))


class _Ticker:
    """在一个耗时阶段里, 每 0.2s 把 "正在思考 1.4s" 写到状态栏。"""

    def __init__(self, label, interval=0.2):
        self.label = label
        self.interval = interval
        self._stop = threading.Event()
        self._start = 0.0
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="StatusTicker"
        )

    def _run(self):
        while not self._stop.wait(self.interval):
            try:
                elapsed = time.perf_counter() - self._start
                visual.set_status(f"{self.label} {elapsed:.1f}s")
            except Exception:
                return

    def __enter__(self):
        self._start = time.perf_counter()
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(timeout=1.0)
        return False


def _dialogue(question="", answer=""):
    visual.set_dialogue(question, answer, len(history) // 2, MAX_HISTORY, LLM_MODEL)


def _to_idle(error=None):
    control.reset_task()
    visual.set_spinner(False)
    visual.clear_waveform()
    visual.clear_progress()
    if history:
        _dialogue(history[-2]["content"], history[-1]["content"])
    else:
        _dialogue()
    visual.set_expression("surprise" if error else "calm")
    visual.set_status(error or STATUS_IDLE)
    visual.set_hint(HINT_ERROR if error else HINT_IDLE)
    control.set_state("idle")


def _abort(stage):
    logger.info("本轮在「%s」阶段被取消", stage)
    visual.set_spinner(False)
    visual.clear_waveform()
    visual.clear_progress()
    control.set_state("cancelling")
    visual.set_expression("calm")
    visual.set_status(STATUS_EXITING if control.shutdown.is_set() else STATUS_CANCELLING)
    visual.set_hint(None)
    _sleep(0.18)


def _error_message(error, state):
    if isinstance(error, sd.PortAudioError):
        return "请检查扬声器或耳机" if state == "speaking" else "请检查默认麦克风和录音权限"
    if isinstance(error, (ConnectionError, TimeoutError)) and state == "thinking":
        return "本机模型响应超时或已断开，请检查 Ollama"
    if isinstance(error, PermissionError):
        return "无法保存音频，请检查文件占用和目录权限"
    if isinstance(error, RuntimeError):
        return str(error) or "请运行助手自检"
    return f"{type(error).__name__}，请查看 assistant.log"


class _StdoutToLog(io.TextIOBase):
    """兜底: DotFace 占着终端时, 任何漏出来的 print 都收进日志。"""

    def write(self, text):
        text = str(text)
        for line in text.splitlines():
            line = line.strip()
            if line:
                logger.info(line)
        return len(text)

    def flush(self):
        pass

    def isatty(self):
        return False


# ============================ 一轮对话 ============================


def _one_round():
    # ---------------- 1. 录音 ----------------
    visual.set_expression("surprise")
    _dialogue()
    visual.set_status(f"{STATUS_LISTENING}  0:00 / {_fmt_clock(RECORD_LIMIT)}")
    visual.set_hint(HINT_LISTENING)
    visual.set_spinner(False)
    visual.clear_progress()
    visual.clear_waveform()

    record_start = time.perf_counter()
    shown_at = [0.0]

    def on_level(levels):
        visual.set_waveform(levels)          # 真实麦克风音浪
        elapsed = time.perf_counter() - record_start
        if elapsed - shown_at[0] >= 0.25:
            shown_at[0] = elapsed
            visual.set_status(f"{STATUS_LISTENING}  {_fmt_clock(elapsed)} / {_fmt_clock(RECORD_LIMIT)}")

    audio_path = record_audio(duration=RECORD_LIMIT, on_audio_level=on_level)
    visual.clear_waveform()

    if control.cancelled:
        _abort("录音")
        return
    if audio_path is None:
        logger.info("没有录到音频, 回到待机")
        visual.set_status("没有录到声音")
        _sleep(1.2)
        return

    logger.info("录音完成: %s", audio_path)

    # ---------------- 2. 识别 → 思考 → 合成 (一直转圈) ----------------
    visual.set_spinner(True)
    try:
        control.set_state("recognizing")
        visual.set_expression("cat")
        visual.set_status(STATUS_RECOGNIZING)
        visual.set_hint(HINT_WORKING)
        with _Ticker(STATUS_RECOGNIZING):
            user_text = recognize(audio_path)

        if control.cancelled:
            _abort("识别")
            return
        if not user_text:
            logger.info("ASR 没有识别到有效语音")
            visual.set_status("没有听清, 请再说一次")
            _sleep(1.2)
            return
        _dialogue(user_text)
        logger.info("识别完成，共 %d 字", len(user_text))

        control.set_state("thinking")
        visual.set_expression("sleepy")
        visual.set_status(STATUS_THINKING)
        last_update = 0.0

        def preview(text):
            nonlocal last_update
            now = time.monotonic()
            if now - last_update >= 0.09:
                _dialogue(user_text, text)
                last_update = now

        with _Ticker(STATUS_THINKING):
            reply = generate_reply(user_text, on_text=preview)

        if control.cancelled:
            _abort("推理")
            return
        if not reply:
            raise RuntimeError("模型没有返回完整回答，请重试")
        _dialogue(user_text, reply)
        logger.info("回答生成完成，共 %d 字", len(reply))

        control.set_state("generating")
        visual.set_expression("wink")
        visual.set_status(STATUS_GENERATING)
        with _Ticker(STATUS_GENERATING):
            audio_output = synthesize(reply)

        if control.cancelled:
            _abort("合成")
            return
        if not audio_output:
            logger.info("语音合成没有产出音频")
            visual.set_status("语音合成失败")
            _sleep(1.2)
            return
    finally:
        visual.set_spinner(False)

    # ---------------- 3. 播放 ----------------
    control.set_state("speaking")
    visual.set_expression("happy")
    visual.set_status(STATUS_SPEAKING)
    visual.set_hint(HINT_SPEAKING)
    visual.set_progress(0.0, 0.0, False)

    paused_now = [False]

    def on_progress(status):
        visual.set_progress(
            status["position"], status["duration"], status["paused"]
        )
        if status["paused"] == paused_now[0]:
            return
        paused_now[0] = status["paused"]
        if status["paused"]:
            # 暂停只改视觉: 内部状态仍然是 speaking, 这样 Space 才能恢复
            control.set_state("speaking")
            visual.set_expression("sleepy")
            visual.set_status(STATUS_PAUSED)
            visual.set_hint(HINT_PAUSED)
        else:
            visual.set_expression("happy")
            visual.set_status(STATUS_SPEAKING)
            visual.set_hint(HINT_SPEAKING)

    try:
        finished = play_audio(audio_output, on_progress=on_progress)
    finally:
        visual.clear_progress()
        visual.set_hint(None)

    if finished and not control.cancelled:
        total = commit_turn(user_text, reply)
        logger.info("本轮完整播完, 已写入记忆 (历史 %d 条)", total)
    else:
        logger.info("播放被中断, 本轮不写入记忆")
        if not control.cancelled:
            raise RuntimeError("播放意外中断，请检查声音输出设备")


# ============================ 主循环 ============================


def _wait_idle():
    """待机: 等 Enter / C / Q, 返回 "start" / "clear" / "quit"。"""
    while True:
        if control.shutdown.is_set():
            return "quit"
        if control.clear_memory.is_set():
            control.clear_memory.clear()
            return "clear"
        if start_recording.is_set():
            # 先离开 idle, 再清事件: 这两条指令之间即使又按了 Enter,
            # keyboard 也会按"录音中"处理, 不会起第二轮
            control.set_state("listening")
            start_recording.clear()
            return "start"
        time.sleep(0.05)


def _conversation_loop():
    error_text = None
    while not control.shutdown.is_set():
        _to_idle(error_text)
        error_text = None
        action = _wait_idle()
        if action == "quit":
            break
        if action == "clear":
            clear_history()
            _dialogue()
            visual.set_status("记忆已清空")
            _sleep(0.6)
            continue
        try:
            _one_round()
        except Exception as error:
            if not control.cancelled:
                logger.exception("本轮对话失败")
                error_text = "提示  " + _error_message(error, control.state)


def self_test():
    """验证本地模型。仅使用示例语音和临时文件，不录音、不外放。"""
    print("  识别测试  ·  SenseVoice", flush=True)
    if ASR_SAMPLE.is_file() and not recognize(ASR_SAMPLE):
        raise RuntimeError("没有识别出随模型提供的中文语音")
    print("  对话测试  ·  Gemma 3 1B", flush=True)
    answer = generate_reply("请只回答你好两个字。")
    if not answer:
        raise RuntimeError("本地模型没有返回完整回答")
    print("  合成测试  ·  Piper 小雅", flush=True)
    with tempfile.TemporaryDirectory(prefix="localai-check-") as folder:
        audio = synthesize("你好，语音助手已准备好。", Path(folder) / "check.wav")
        if not audio:
            raise RuntimeError("语音合成没有产生音频")
        # 按麦克风采样率回读，避免识别库在控制台打印内部重采样路径。
        import numpy as np
        import soundfile as sf
        from config import ASR_SAMPLE_RATE
        samples, rate = sf.read(audio, dtype="float32")
        if rate != ASR_SAMPLE_RATE:
            positions = np.arange(0, len(samples), rate / ASR_SAMPLE_RATE)
            samples = np.interp(positions, np.arange(len(samples)), samples)
            audio = Path(folder) / "check-16k.wav"
            sf.write(audio, samples, ASR_SAMPLE_RATE)
        if "你好" not in recognize(audio):
            raise RuntimeError("合成语音未能通过中文回读测试")
    print("自检通过。已验证设备参数、语音识别、本地对话和语音合成。")


def _interactive():
    try:
        visual.start()
        start_keyboard_listener()
        with contextlib.redirect_stdout(_StdoutToLog()):
            _conversation_loop()
    finally:
        control.exit()
        control.set_state("exiting")
        try:
            visual.stop()
        finally:
            stop_keyboard_listener()


def main():
    parser = argparse.ArgumentParser(description="本地语音助手")
    parser.add_argument("--check", action="store_true", help="只运行离线自检，不录音、不外放")
    args = parser.parse_args()
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        logging.basicConfig(filename=LOG_DIR / "assistant.log", level=logging.INFO,
                            encoding="utf-8", format="%(asctime)s [%(levelname)s] %(message)s")
        logger.info("本地语音助手启动  %s", LLM_MODEL)
        print("本地语音助手  ·  正在检查设备和模型", flush=True)
        problems = check_environment()
        if problems:
            raise RuntimeError("\n".join(problems))
        print("  输入  · ", sd.query_devices(ASR_DEVICE, "input")["name"])
        print("  输出  · ", sd.query_devices(kind="output")["name"])
        prewarm()
        with local_service() as mode:
            print(f"  模型  ·  {LLM_MODEL}  ·  {mode}", flush=True)
            if args.check:
                self_test()
            else:
                _interactive()
    except KeyboardInterrupt:
        control.exit()
    except Exception as error:
        logger.exception("助手启动或运行失败")
        print(f"\n助手未能正常运行。{error}\n日志位置  {LOG_DIR / 'assistant.log'}", file=sys.stderr)
        return 1
    finally:
        stop_synthesis()
        logging.shutdown()
    if not args.check:
        print("\n本地语音助手已关闭。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
