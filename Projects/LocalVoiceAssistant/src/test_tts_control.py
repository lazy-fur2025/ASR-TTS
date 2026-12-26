from control import control
from keyboard import start_keyboard_listener
from tts import synthesize

import time

start_keyboard_listener()
control.reset_task()
control.set_state("generating")

print("正在调用 Piper 合成...")
print("[Esc] 中断合成")
print("[Q] 中断并退出")

TEXT = (
    "在很久很久以前，有一只住在山脚下的小狐狸。它每天傍晚都会跑到河边，"
    "看着夕阳把水面染成橘红色，然后数一数今天捡到了几颗野果。"
    "有一天，它遇见了一只迷路的兔子和一只爱睡觉的刺猬，"
    "它们一起穿过森林，越过小溪，最后在月亮升起的时候回到了家。"
    "从此以后，小狐狸每天傍晚都会在河边等它们，一起看夕阳，一起数星星。"
)

start = time.perf_counter()

try:
    audio = synthesize(TEXT)

    if audio is None:
        print("\n合成已取消。")
    else:
        print(f"\n合成完成：{audio}")

    print(f"\n耗时：{time.perf_counter() - start:.2f} 秒")
finally:
    control.exit()
