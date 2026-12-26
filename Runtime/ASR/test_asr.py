"""优先测试自己录制的 test_voice.wav；没有录音时使用随模型提供的中文样本。"""
import argparse
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Projects/LocalVoiceAssistant/src"))
from asr import recognize
from config import AUDIO_DIR, ASR_SAMPLE


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", type=Path, nargs="?", help="指定要测试的语音文件")
    args = parser.parse_args()
    recorded = AUDIO_DIR / "Input/test_voice.wav"
    audio = args.audio or (recorded if recorded.is_file() else ASR_SAMPLE)
    if not audio.is_file():
        parser.error(f"找不到语音文件 {audio}，请指定文件路径")
    print("测试音频", audio)
    start = time.perf_counter()
    result = recognize(audio)
    if not result:
        raise SystemExit("没有识别到语音。")
    print("识别结果", result)
    print(f"总耗时 {time.perf_counter()-start:.2f} 秒")


if __name__ == "__main__":
    main()
