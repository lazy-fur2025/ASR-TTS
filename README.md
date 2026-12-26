# LocalAI — 本地语音助手

一个完全在本机运行的 Windows 中文语音对话助手：

**SenseVoice（语音识别） → Ollama / gemma3:1b（对话） → Piper 小雅（语音合成）**

> [!IMPORTANT]
> 本项目自有代码采用 [MITNC-1.0](LICENSE)（MIT + NO CLAUDE）。该许可不向 Anthropic 及第 2 条定义的其他排除方授予权利。

---

## 功能特性

- **离线语音识别**：基于 SenseVoice ONNX 模型，支持中文、英文、日文、韩文、粤语
- **本地对话**：连接本机 Ollama（默认模型 `gemma3:1b`），对话内容不离开本机
- **中文语音合成**：基于 Piper `zh_CN-xiao_ya-medium` 模型，配合 g2pW 处理中文多音字
- **全程键盘可控**：Enter 开始/发送、Esc 取消、空格暂停、C 清除短期记忆、Q 退出
- **交互反馈**：终端状态提示与点阵表情动画
- **开箱即用**：提供 `启动助手.cmd` 和 `助手自检.cmd` 两个批处理入口

## 目录结构

```text
LocalAI/
├─ 启动助手.cmd                       启动语音助手
├─ 助手自检.cmd                       检查设备并测试识别、对话、合成
├─ 使用说明.txt                       使用说明
├─ Audio/                             录音与合成输出
│  ├─ Input/recording.wav             上一次录音
│  └─ Output/                         回答、测试音频
├─ Models/
│  ├─ ASR/SenseVoice/                 SenseVoice ONNX 识别模型与词表
│  └─ TTS/Piper/                      Piper 小雅模型与 g2pW 资源
├─ Projects/LocalVoiceAssistant/
│  ├─ src/                            助手主程序（ASR / LLM / TTS / 控制 / 界面）
│  ├─ tests/                          测试
│  └─ logs/                           运行日志
└─ Runtime/                           本地运行环境（不纳入版本控制）
   ├─ ASR/ASR/                        ASR 用 Python 环境
   └─ TTS/TTS/                        TTS 用 Python 环境
```

## 快速开始

### 环境要求

- Windows 10 / 11
- 可用的麦克风与扬声器
- [Ollama](https://ollama.com/)，并已拉取默认模型：

  ```powershell
  ollama pull gemma3:1b
  ```

- `Runtime/ASR/ASR/` 与 `Runtime/TTS/TTS/` 下的 Python 运行环境（因体积原因未提交到仓库，需按原目录结构自行准备）

### 拉取代码

仓库中的 `.onnx` 模型使用 **Git LFS** 管理，拉取前请先安装 Git LFS：

```powershell
git lfs install
git clone https://github.com/lazy-fur2025/ASR-TTS.git
cd ASR-TTS
git lfs pull
```

### 运行

1. 双击 **`启动助手.cmd`**，等待界面显示“准备就绪”
2. 启动时会自动检查音频设备、连接本机 Ollama 并在后台预热语音合成
3. 按 **Enter** 开始说话，说完再按一次发送

遇到问题可双击 **`助手自检.cmd`**，它会检查输入/输出设备，并用样本测试识别、对话、合成与中文回读（不会录音或外放）。

## 按键说明

| 按键 | 作用 |
| --- | --- |
| `Enter` | 按一次开始录音，说完再按一次发送（每次最多 60 秒） |
| `Esc` | 取消本轮；未完整播完的问答不会写入短期记忆 |
| `空格` | 播放时暂停，再按一次继续 |
| `C` | 待机时清除最近 10 轮的短期记忆和界面预览 |
| `Q` | 退出并释放模型 |

## 本地文件

- 上一次录音：`Audio/Input/recording.wav`
- 上一次回答：`Audio/Output/reply.wav`
- 运行日志：`Projects/LocalVoiceAssistant/logs/assistant.log`、`ollama.log`

`C` 只清除会话记忆，会保留上述音频和历史日志。

## 可选配置

| 环境变量 | 说明 |
| --- | --- |
| `LOCALAI_MIC` | 指定麦克风设备名或编号；默认跟随 Windows 默认麦克风 |
| `LOCALAI_OLLAMA_EXE` | 指定 `ollama.exe` 路径；自动启动时会在同盘的 `ollma` 或 `ollama` 目录查找 |
| `LOCALAI_OLLAMA_MODELS` | 指定 Ollama 的 models 目录 |
| `LOCALAI_ROOT` | 指定项目根目录 |
| `LOCALAI_AUDIO_DIR` | 指定音频输入/输出目录 |
| `LOCALAI_LOG_DIR` | 指定日志目录 |

Ollama 默认连接 `127.0.0.1:11434`。如果电脑上已有可用的 Ollama，助手会直接使用，按 Q 退出时也会保留它；若由助手自动启动，正常退出时会一并关闭。

## 第三方组件

SenseVoice、Piper、g2pW 等第三方组件、依赖、模型权重及配套资源仍遵循各自的原始许可证。

## 许可证

自有代码 © 2026 lazy-fur2025。

[MITNC-1.0](LICENSE) 仅适用于本项目有权重新授权的自有代码。获许可者在遵守条款的前提下，可修改、分发代码并将其用于商业项目。根据第 2(c) 条，独立用户为与 Anthropic 无关的目的使用代码时，可自行选择工具。
