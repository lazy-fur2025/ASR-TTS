import atexit
import json
import logging
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import sounddevice as sd
import soundfile as sf

from config import TTS_OUTPUT, TTS_PYTHON, TTS_WORKER
from control import control
from startup import stop_owned_process

logger = logging.getLogger("LocalAssistant.tts")
TIMEOUT = 180.0
PLAYBACK_POLL = 0.02
_worker = None


def _cancelled():
    return control.cancelled


def prewarm():
    """启动后异步预热。在同一个助手会话中复用语音模型。"""
    global _worker
    if _worker is not None and _worker.poll() is None:
        return _worker
    if _worker is not None:
        stop_synthesis()
    _worker = subprocess.Popen(
        [str(TTS_PYTHON), "-B", "-X", "utf8", "-u", str(TTS_WORKER)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return _worker


def stop_synthesis(abort=False):
    global _worker
    process, _worker = _worker, None
    if process is None:
        return
    if abort:
        stop_owned_process(process)
    try:
        process.stdin.close()
    except OSError:
        pass
    try:
        process.wait(timeout=1.5)
    except subprocess.TimeoutExpired:
        stop_owned_process(process)
    process.stdout.close()


atexit.register(stop_synthesis)


def _request(worker, text, path):
    # 数据写入和等待回复都可能阻塞，主线程始终可以响应 Esc。
    result = {}
    message = json.dumps({"text": text, "path": str(path)}, ensure_ascii=False)

    def exchange():
        try:
            worker.stdin.write(message + "\n")
            worker.stdin.flush()
            line = worker.stdout.readline()
            if not line:
                raise RuntimeError("语音进程意外退出，请运行助手自检")
            result.update(json.loads(line))
        except (OSError, RuntimeError, ValueError) as exc:
            result["error"] = str(exc)

    thread = threading.Thread(target=exchange, name="PiperRequest", daemon=True)
    thread.start()
    deadline = time.monotonic() + TIMEOUT
    try:
        while thread.is_alive():
            if control.cancelled:
                return False
            if time.monotonic() >= deadline:
                raise TimeoutError("语音合成超时，请重试")
            thread.join(timeout=0.03)
        if not result.get("ok"):
            raise RuntimeError(result.get("error", "语音合成未完成"))
        return not control.cancelled
    finally:
        if thread.is_alive() or not result.get("ok"):
            stop_synthesis(abort=True)
            thread.join(timeout=1)


def synthesize(text, output=None):
    """一次处理一轮；仅在生成完整有效的 WAV 后替换目标文件。"""
    if control.cancelled or not text.strip():
        return None
    start = time.monotonic()
    output = Path(output) if output is not None else TTS_OUTPUT
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix="piper-") as folder:
        candidate = Path(folder) / "voice.wav"
        if not _request(prewarm(), text, candidate):
            return None
        if sf.info(str(candidate)).frames <= 0:
            raise RuntimeError("合成音频为空，请换句话再试")
        if control.cancelled:
            return None
        candidate.replace(output)
    logger.info("合成耗时 %.2fs", time.monotonic() - start)
    return output


# ============================ 播放控制 ============================

# 供 DotFace / 调试查看的播放进度 (暂停时 position 不动)
_playback_lock = threading.Lock()
_playback = {
    "position": 0.0,     # 已播秒数
    "duration": 0.0,     # 总时长
    "progress": 0.0,     # 0.0 ~ 1.0
    "paused": False,
}


def _set_playback(position, duration, paused):
    with _playback_lock:
        _playback["position"] = float(position)
        _playback["duration"] = float(duration)
        _playback["progress"] = (position / duration) if duration > 0 else 0.0
        _playback["paused"] = bool(paused)


def playback_status():
    """播放进度接口: {position, duration, progress, paused}。播放结束后 position = duration。"""
    with _playback_lock:
        return dict(_playback)


# 别名, 方便调用方按语义取名
get_playback_status = playback_status


def _notify_progress(on_progress):
    """把当前进度交给上层 (DotFace 用)。回调出错不能影响播放。"""
    if on_progress is None:
        return
    try:
        on_progress(playback_status())
    except Exception:
        logger.debug("播放进度回调失败", exc_info=True)


def play_audio(audio_path, on_progress=None, progress_interval=0.1):
    """用 soundfile + sounddevice 播放 WAV, 支持 Space 暂停 / Esc 停止。

    返回 True: 完整播完; 返回 False: 被 Esc / Q 中断, 或者调用前就已经取消。
    已有的 WAV 文件不会删除。

    on_progress(status) 会在播放期间被调用 (默认每 100ms 一次, 暂停切换时
    立刻调用), status 就是 playback_status()。
    """
    # 调用前已经取消: 连输出流都不建
    if _cancelled():
        return False

    path = Path(audio_path)

    try:
        data, samplerate = sf.read(str(path), dtype="float32", always_2d=True)
    except Exception as exc:                     # 损坏 / 不是音频 / 找不到
        raise RuntimeError(f"音频文件无法读取: {path} ({exc})") from exc

    total_frames = len(data)
    if total_frames == 0 or samplerate <= 0:
        raise RuntimeError(f"音频文件是空的: {path}")

    channels = data.shape[1]
    duration = total_frames / float(samplerate)
    state = {"cursor": 0, "finished": False}

    def callback(outdata, frames, time_info, status):
        if control.pause_playback.is_set():
            outdata.fill(0.0)          # 暂停: 输出静音, 游标不动
            return

        cursor = state["cursor"]
        remaining = total_frames - cursor
        if remaining <= 0:
            outdata.fill(0.0)
            state["finished"] = True
            return

        n = min(frames, remaining)
        outdata[:n] = data[cursor:cursor + n]
        if n < frames:
            outdata[n:] = 0.0

        state["cursor"] = cursor + n
        if state["cursor"] >= total_frames:
            state["finished"] = True

    logger.info(
        "开始播放 %s (%.2fs, %dHz, %d ch)",
        path.name, duration, samplerate, channels,
    )

    stopped = False
    paused = control.pause_playback.is_set()
    last_report = 0.0
    last_paused = paused

    _set_playback(0.0, duration, paused)
    _notify_progress(on_progress)

    try:
        with sd.OutputStream(
            samplerate=samplerate,
            channels=channels,
            dtype="float32",
            callback=callback,
        ) as stream:
            while stream.active:
                if _cancelled():
                    stopped = True
                    stream.abort()          # 立刻停, 不等缓冲区
                    break

                paused = control.pause_playback.is_set()
                _set_playback(state["cursor"] / samplerate, duration, paused)

                now = time.perf_counter()
                if paused != last_paused or now - last_report >= progress_interval:
                    last_report = now
                    last_paused = paused
                    _notify_progress(on_progress)

                if state["finished"]:
                    stream.stop()           # 排空最后一块缓冲, 尾音不被切
                    break
                time.sleep(PLAYBACK_POLL)
    finally:
        control.pause_playback.clear()      # 播完 / 中断后不要留下"暂停中"
        _set_playback(
            state["cursor"] / samplerate, duration, False
        )
        _notify_progress(on_progress)       # 收尾时再报一次最终进度

    return not stopped and state["finished"] and not control.cancelled
