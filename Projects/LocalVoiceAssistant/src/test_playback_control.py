from control import control
from keyboard import start_keyboard_listener
from tts import play_audio, playback_status, synthesize

import time

TEXT = (
    "在很久很久以前，有一只住在山脚下的小狐狸。它每天傍晚都会跑到河边，"
    "看着夕阳把水面染成橘红色，然后数一数今天捡到了几颗野果。"
    "有一天，它遇见了一只迷路的兔子和一只爱睡觉的刺猬，"
    "它们一起穿过森林，越过小溪，最后在月亮升起的时候回到了家。"
)

start_keyboard_listener()
control.reset_task()

print("[Enter] 开始合成并播放")
print("[Space] 暂停 / 继续    [Esc] 停止播放    [Q] 停止并退出")

try:
    while not control.shutdown.is_set():
        control.set_state("generating")
        print("\n正在合成...")
        audio = synthesize(TEXT)

        if audio is None:
            print("合成已取消。")
            control.reset_task()
            continue

        control.set_state("speaking")
        print("[SPACE] 暂停  [ESC] 停止")

        start = time.perf_counter()
        finished = play_audio(audio)
        elapsed = time.perf_counter() - start

        status = playback_status()
        print(
            f"播放{'完成' if finished else '已停止'}："
            f"{status['position']:.2f}s / {status['duration']:.2f}s"
            f"（进度 {status['progress'] * 100:.0f}%，用时 {elapsed:.2f}s）"
        )

        if not finished:
            print("本轮已取消。")

        control.reset_task()

finally:
    control.exit()
