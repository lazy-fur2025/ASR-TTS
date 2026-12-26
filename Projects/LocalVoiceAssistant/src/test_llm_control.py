from control import control
from keyboard import start_keyboard_listener
from llm import commit_turn, generate_reply, history

import time

start_keyboard_listener()
control.reset_task()
control.set_state("thinking")

print("正在调用 Gemma...")
print("[Esc] 中断推理")
print("[Q] 中断并退出")

start = time.perf_counter()

try:
    reply = generate_reply(
        "请写一篇关于狐狸探索神秘森林的长篇童话故事，"
        "尽可能详细，至少一千字。"
    )

    if reply is None:
        print("\n推理已取消或未完整结束。")
    else:
        print("\n推理完成：")
        print(reply)
        # 030-F: 生成与记忆分离, 演示"回答确实交付后才写历史"
        commit_turn(
            "请写一篇关于狐狸探索神秘森林的长篇童话故事，"
            "尽可能详细，至少一千字。",
            reply,
        )

    print(f"\n耗时：{time.perf_counter() - start:.2f} 秒")
    print(f"历史消息数量：{len(history)}")
finally:
    control.exit()
