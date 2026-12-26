"""本地依赖检查和助手专用的 Ollama 生命周期。"""
from contextlib import contextmanager
import http.client
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import time
from urllib.parse import urlsplit

import sounddevice as sd

import config as cfg

logger = logging.getLogger("LocalAssistant.startup")


def check_environment():
    """收集启动问题。只查询音频设备，不采集或播放声音。"""
    problems = []
    for path, label in (
        (cfg.ASR_MODEL, "识别模型"), (cfg.ASR_TOKENS, "识别词表"),
        (cfg.TTS_PYTHON, "合成运行环境"), (cfg.TTS_WORKER, "合成程序"),
        (cfg.TTS_MODEL, "合成模型"), (Path(str(cfg.TTS_MODEL) + ".json"), "合成配置"),
        (cfg.TTS_RESOURCES / "g2pW/g2pw.onnx", "中文发音模型"),
        (cfg.TTS_RESOURCES / "g2pW/MONOPHONIC_CHARS.txt", "单音字表"),
        (cfg.TTS_RESOURCES / "g2pW/POLYPHONIC_CHARS.txt", "多音字表"),
    ):
        if not path.is_file() or not path.stat().st_size:
            problems.append(f"{label}缺失或为空  {path}")
    for folder in (cfg.AUDIO_INPUT.parent, cfg.TTS_OUTPUT.parent):
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            problems.append(f"无法创建音频目录 {folder}  {exc}")
    try:
        sd.check_input_settings(device=cfg.ASR_DEVICE, channels=1,
                                samplerate=cfg.ASR_SAMPLE_RATE, dtype="float32")
    except (ValueError, sd.PortAudioError) as exc:
        problems.append(f"请检查默认麦克风或 LOCALAI_MIC（单声道 16 kHz）  {exc}")
    try:
        with Path(str(cfg.TTS_MODEL) + ".json").open(encoding="utf-8") as stream:
            rate = json.load(stream)["audio"]["sample_rate"]
        sd.check_output_settings(channels=1, samplerate=rate, dtype="float32")
    except (ValueError, KeyError, OSError, sd.PortAudioError) as exc:
        problems.append(f"请检查声音输出设备和合成模型配置  {exc}")
    return problems


def stop_owned_process(process):
    """只处理本次 Popen 返回且仍在运行的进程及其子进程。"""
    if process.poll() is not None:
        return
    try:
        subprocess.run(
            ["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        logger.warning("无法结束子进程树", exc_info=True)
    if process.poll() is None:
        process.terminate()
    process.wait(timeout=5)


def _model_names(url):
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=4)
    try:
        conn.request("GET", "/api/tags")
        with conn.getresponse() as response:
            if response.status != 200:
                raise RuntimeError(f"{url.netloc} 的模型列表不可用，HTTP {response.status}")
            data = json.load(response)
            return {item.get("name") or item.get("model") for item in data["models"]}
    finally:
        conn.close()


def _find_ollama():
    root = cfg.ROOT
    locations = (root / "Runtime/Ollama", root.parent / "ollma", root.parent / "ollama")
    manual = os.getenv("LOCALAI_OLLAMA_EXE")
    if manual:
        exe = Path(manual)
    else:
        exe = next((p / "ollama.exe" for p in locations if (p / "ollama.exe").is_file()), None)
        if not exe:
            installed = shutil.which("ollama.exe")
            exe = Path(installed) if installed else None
    if not exe or not exe.is_file():
        raise RuntimeError("找不到 ollama.exe，请设置 LOCALAI_OLLAMA_EXE 或先启动本机 Ollama")
    store = os.getenv("LOCALAI_OLLAMA_MODELS") or os.getenv("OLLAMA_MODELS")
    candidates = [Path(store)] if store else [
        exe.parent / "models", *(p / "models" for p in locations), Path.home() / ".ollama/models"
    ]
    for directory in candidates:
        if (directory / "blobs").is_dir() and any(
            (directory / name).is_dir() for name in ("manifests", "manifests-v2")
        ):
            return exe.resolve(), directory.resolve()
    raise RuntimeError("找不到 Ollama 模型目录，请将 LOCALAI_OLLAMA_MODELS 指向已有的 models 文件夹")


@contextmanager
def local_service():
    """优先复用已运行的 Ollama，只关闭助手自己启动的服务。"""
    url = urlsplit(cfg.OLLAMA_API)
    if url.hostname != "127.0.0.1" or url.scheme != "http":
        raise ValueError("助手仅连接 127.0.0.1 上的本地 Ollama")
    server = None
    try:
        try:
            names = _model_names(url)
        except TimeoutError as exc:
            raise RuntimeError("本机 Ollama 没有响应，请检查 11434 端口上的服务") from exc
        except ConnectionRefusedError:
            exe, models = _find_ollama()
            print(f"正在启动本地 Ollama  ·  {cfg.LLM_MODEL}", flush=True)
            env = dict(os.environ, OLLAMA_HOST=url.netloc, OLLAMA_MODELS=str(models),
                       OLLAMA_NO_CLOUD="1", OLLAMA_NOPRUNE="1")
            cfg.LOG_DIR.mkdir(parents=True, exist_ok=True)
            log_path = cfg.LOG_DIR / "ollama.log"
            with log_path.open("ab") as log:
                server = subprocess.Popen(
                    [str(exe), "serve"], cwd=exe.parent, env=env, stdin=subprocess.DEVNULL,
                    stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW,
                )
            deadline = time.monotonic() + 30
            while True:
                if server.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError(f"Ollama 启动失败，请查看 {log_path}")
                try:
                    names = _model_names(url)
                    break
                except (ConnectionError, TimeoutError, http.client.RemoteDisconnected):
                    time.sleep(0.15)
        if cfg.LLM_MODEL not in names:
            raise RuntimeError(
                f"本机 Ollama 缺少 {cfg.LLM_MODEL}，请检查模型目录。"
                f"当前可用模型为 {', '.join(sorted(filter(None, names))) or '空'}"
            )
        yield "助手自动启动" if server else "复用已有服务"
    finally:
        if server is not None:
            stop_owned_process(server)
