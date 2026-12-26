from control import control
from keyboard import (
    start_keyboard_listener,
    start_recording,
)
from asr import record_audio

start_keyboard_listener()

try:
    while not control.shutdown.is_set():
        control.set_state("idle")
        print("\n[Enter] 开始录音")
        print("[Q] 退出")

        while not start_recording.wait(0.05):
            if control.shutdown.is_set():
                break
        if control.shutdown.is_set():
            break

        start_recording.clear()
        control.reset_task()
        control.set_state("listening")

        print("正在录音...")
        print("[Enter] 结束录音")
        print("[Esc] 取消录音")

        audio_path = record_audio(duration=60)

        if audio_path is None:
            print("录音已取消")
        else:
            print(f"录音已保存：{audio_path}")
finally:
    control.exit()
