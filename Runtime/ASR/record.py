"""录制测试语音。默认跟随 Windows 麦克风，最长 8 秒。"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Projects/LocalVoiceAssistant/src"))
import sounddevice as sd
from asr import record_audio
from config import ASR_DEVICE, AUDIO_DIR


def main():
    print("录音设备", sd.query_devices(ASR_DEVICE, "input")["name"])
    print("请说一段普通话，8 秒后自动结束。")
    audio = record_audio(duration=8, output=AUDIO_DIR / "Input/test_voice.wav")
    if audio is None:
        raise SystemExit("没有采集到声音，请检查麦克风。")
    print("录音已保存至", audio)


if __name__ == "__main__":
    main()
