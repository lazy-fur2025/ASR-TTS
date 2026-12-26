from functools import lru_cache
import logging
import math
import queue
import time

import numpy as np
import sounddevice as sd
import soundfile as sf
import sherpa_onnx

from config import (
    ASR_MODEL,
    ASR_TOKENS,
    ASR_DEVICE,
    ASR_SAMPLE_RATE,
    AUDIO_INPUT,
)
from control import control

logger = logging.getLogger("LocalAssistant.asr")

WAVE_BARS = 32          # 推给界面的音浪格数
RMS_FLOOR_DB = -55.0    # 低于这个分贝当作绝对安静
RMS_CEIL_DB = -15.0     # 高于这个分贝就画满
BLOCK_FRAMES = 1024     # 每个音频块 = 64ms @ 16kHz


def audio_level(rms):
    """RMS 幅值 → 0..1 的显示音量。

    用分贝映射而不是直接线性: 人说话和安静环境差几十倍, 线性映射的话
    要么一直是 0, 要么一开口就顶满。
    """
    if rms <= 1e-7:
        return 0.0
    db = 20.0 * math.log10(rms)
    level = (db - RMS_FLOOR_DB) / (RMS_CEIL_DB - RMS_FLOOR_DB)
    return max(0.0, min(1.0, level))


def record_audio(duration=60, on_audio_level=None, output=None):
    """录 duration 秒 (默认是安全上限, 按 Enter 可以提前结束),
    同时把每个音频块的音量通过 on_audio_level 推出去。

    音频只写进 chunks, 音量分析只读不写, 送给 SenseVoice 的还是原始采样。
    被 Esc 取消时返回 None。
    """
    if control.cancel_task.is_set() or control.shutdown.is_set():
        return None

    sd.check_input_settings(
        device=ASR_DEVICE,
        channels=1,
        samplerate=ASR_SAMPLE_RATE,
        dtype="float32",
    )

    output = AUDIO_INPUT if output is None else output
    output.parent.mkdir(parents=True, exist_ok=True)

    audio_queue = queue.Queue()
    chunks = []
    levels = [0.0] * WAVE_BARS
    total_frames = int(duration * ASR_SAMPLE_RATE)
    collected_frames = 0

    def callback(indata, frames, time_info, status):
        audio_queue.put(indata.copy())

    logger.info("开始录音, 上限 %.0f 秒", duration)

    deadline = time.monotonic() + duration
    with sd.InputStream(
        samplerate=ASR_SAMPLE_RATE,
        channels=1,
        dtype="float32",
        device=ASR_DEVICE,
        callback=callback,
        blocksize=BLOCK_FRAMES,
    ):
        last_block = time.monotonic()
        while (
            collected_frames < total_frames
            and not control.stop_recording.is_set()
            and not control.cancel_task.is_set()
            and not control.shutdown.is_set()
        ):
            # 设备断开后帧数可能不再增长，独立检查总时限和连续无回调时间。
            now = time.monotonic()
            remaining = deadline - now
            if remaining <= 0:
                break
            if now - last_block >= 3.0:
                raise RuntimeError("麦克风已停止传送音频，请检查连接或默认输入设备")
            try:
                block = audio_queue.get(timeout=min(0.05, remaining))
            except queue.Empty:
                continue
            last_block = time.monotonic()
            chunks.append(block)
            collected_frames += len(block)

            if on_audio_level is not None:
                rms = float(np.sqrt(np.mean(np.square(block), dtype=np.float64)))
                levels = levels[1:] + [audio_level(rms)]
                try:
                    on_audio_level(list(levels))
                except Exception:
                    pass      # 音浪只是显示, 不能因为它打断录音

    if control.cancelled:
        return None
    if not chunks:
        logger.info("没有采集到音频")
        return None

    audio = np.concatenate(chunks, axis=0)[:total_frames]

    sf.write(
        str(output),
        audio,
        ASR_SAMPLE_RATE,
        subtype="PCM_16",
    )

    logger.info("录音完成: %s", output)
    return output


@lru_cache(maxsize=1)
def get_recognizer():
    return sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(ASR_MODEL),
        tokens=str(ASR_TOKENS),
        use_itn=True,
        num_threads=4,
        debug=False,
    )


def recognize(audio_path):
    start = time.perf_counter()

    if control.cancel_task.is_set() or control.shutdown.is_set():
        return ""

    recognizer = get_recognizer()
    audio, sample_rate = sf.read(
        str(audio_path),
        dtype="float32",
        always_2d=True,
    )

    audio = audio.mean(axis=1)

    stream = recognizer.create_stream()
    stream.accept_waveform(sample_rate, audio)
    recognizer.decode_stream(stream)

    text = stream.result.text.strip()

    logger.info("ASR 耗时 %.2fs", time.perf_counter() - start)

    return "" if control.cancelled else text
