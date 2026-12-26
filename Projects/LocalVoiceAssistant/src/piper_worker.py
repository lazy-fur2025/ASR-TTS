"""由 TTS 环境执行。每行一个 JSON 请求，整次会话共用一份 Piper 模型。"""
import json
import os
import sys
import wave

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"


def main():
    protocol = sys.stdout
    sys.stdout = sys.stderr  # 第三方库的提示不能混进 JSON 响应

    def send(**data):
        print(json.dumps(data, ensure_ascii=False), file=protocol, flush=True)

    try:
        from piper_tts.voice import PiperVoice
        from config import TTS_MODEL, TTS_RESOURCES
        voice = PiperVoice.load(TTS_MODEL, download_dir=TTS_RESOURCES)
        voice.phonemize("你好")
    except Exception as error:
        send(error=f"Piper 加载失败，{error}")
        return 1

    for line in sys.stdin:
        try:
            job = json.loads(line)
            with wave.open(job["path"], "wb") as output:
                voice.synthesize_wav(job["text"], output)
            send(ok=True)
        except Exception as error:
            send(error=f"Piper 合成失败，{error}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
