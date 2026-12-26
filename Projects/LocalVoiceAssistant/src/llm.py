import http.client
import io
import json
import logging
import select
import time
from urllib.parse import urlsplit

from control import control
from config import (
    OLLAMA_API,
    LLM_MODEL,
    LLM_KEEP_ALIVE,
    SYSTEM_PROMPT,
)

logger = logging.getLogger("LocalAssistant.llm")

MAX_HISTORY = 10
history = []


class _CancellableReader(io.RawIOBase):
    """在每次底层读取前等待可读信号，保留标准库的 HTTP 分块解析。"""
    def __init__(self, sock, raw):
        self.sock = sock
        self.raw = raw

    def readable(self):
        return True

    def readinto(self, buffer):
        deadline = time.monotonic() + 180
        while not control.cancelled:
            if select.select([self.sock], [], [], 0.025)[0]:
                return self.raw.readinto(buffer)
            if time.monotonic() >= deadline:
                raise TimeoutError("等待本地模型响应超时")
        raise InterruptedError("已取消")

    def close(self):
        self.raw.close()
        super().close()


class _LocalResponse(http.client.HTTPResponse):
    def __init__(self, sock, *args, **kwargs):
        super().__init__(sock, *args, **kwargs)
        # 必须包住响应头和正文；直接 shutdown 在 Windows 上可能唤不醒 select。
        self.fp = io.BufferedReader(_CancellableReader(sock, self.fp.detach()))


def generate_reply(user_text: str, on_text=None):
    """仅返回完整回答。对话记忆由播放成功后的 commit_turn 提交。"""
    if control.cancelled:
        return None
    url = urlsplit(OLLAMA_API)
    if url.hostname != "127.0.0.1" or url.scheme != "http":
        raise ValueError("只支持本机 Ollama 服务")
    payload = {
        "model": LLM_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            *history,
            {"role": "user", "content": user_text},
        ],
        "stream": True,
        "keep_alive": LLM_KEEP_ALIVE,
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    # 本机服务已在启动时检查过，不使用系统代理。
    connection = http.client.HTTPConnection(url.hostname, url.port, timeout=0.4)
    connection.response_class = _LocalResponse
    try:
        connection.connect()
        if control.cancelled:
            return None
        connection.sock.settimeout(2)
        connection.request("POST", url.path, body, {"Content-Type": "application/json"})
        with connection.getresponse() as response:
            if response.status != 200:
                raise RuntimeError(f"Ollama 返回 HTTP {response.status}，请检查模型 {LLM_MODEL}")
            parts = []
            for line in response:
                if control.cancelled:
                    return None
                if not line.strip():
                    continue
                chunk = json.loads(line)
                if chunk.get("error"):
                    raise RuntimeError(f"Ollama 返回错误：{chunk['error']}")
                piece = chunk.get("message", {}).get("content", "")
                if piece:
                    parts.append(piece)
                    if on_text:
                        on_text("".join(parts))
                if chunk.get("done"):
                    return None if control.cancelled else "".join(parts).strip()
        return None
    except (OSError, http.client.HTTPException, ValueError, RuntimeError):
        if control.cancelled:
            return None
        raise
    finally:
        connection.close()


def commit_turn(user_text, reply):
    """把一轮问答写进短期记忆 (只有回答完整播完才该调用)。

    返回提交后的历史条数。
    """
    if not user_text or not reply:
        return len(history)

    history.append({"role": "user", "content": user_text})
    history.append({"role": "assistant", "content": reply})

    # 保留最近 MAX_HISTORY 轮对话
    if len(history) > MAX_HISTORY * 2:
        del history[:-(MAX_HISTORY * 2)]

    return len(history)


def clear_history():
    """清空短期记忆, 返回清掉了多少条消息。"""
    count = len(history)
    history.clear()
    logger.info("对话记忆已清空 (%d 条)", count)
    return count
