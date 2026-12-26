"""助手配置。默认使用同一目录树中的模型，也可通过环境变量指定目录和设备。"""
import os
from pathlib import Path

ROOT = Path(os.environ.get("LOCALAI_ROOT") or Path(__file__).resolve().parents[3]).resolve()
AUDIO_DIR = Path(os.environ.get("LOCALAI_AUDIO_DIR") or ROOT / "Audio")
AUDIO_INPUT = AUDIO_DIR / "Input/recording.wav"
TTS_OUTPUT = AUDIO_DIR / "Output/reply.wav"
LOG_DIR = Path(os.environ.get("LOCALAI_LOG_DIR") or Path(__file__).resolve().parents[1] / "logs")

ASR_MODEL = ROOT / "Models/ASR/SenseVoice/model.int8.onnx"
ASR_TOKENS = ASR_MODEL.with_name("tokens.txt")
ASR_SAMPLE = ASR_MODEL.parent / "test_wavs/zh.wav"
_mic = os.environ.get("LOCALAI_MIC", "").strip()
ASR_DEVICE = int(_mic) if _mic.isdecimal() else (_mic or None)
ASR_SAMPLE_RATE = 16000
RECORD_LIMIT = 60

OLLAMA_API = "http://127.0.0.1:11434/api/chat"
LLM_MODEL = "gemma3:1b"
LLM_KEEP_ALIVE = "5m"

TTS_PYTHON = ROOT / "Runtime/TTS/TTS/Scripts/python.exe"
TTS_SCRIPT = ROOT / "Runtime/TTS/tts.ps1"
TTS_MODEL = ROOT / "Models/TTS/Piper/zh_CN-xiao_ya-medium.onnx"
TTS_RESOURCES = TTS_MODEL.parent / "resources"
TTS_WORKER = Path(__file__).with_name("piper_worker.py")

SYSTEM_PROMPT = """
你是一个运行在本地电脑上的中文语音助手。
请使用自然、简洁的中文回答。
避免不必要的长篇解释。
"""
