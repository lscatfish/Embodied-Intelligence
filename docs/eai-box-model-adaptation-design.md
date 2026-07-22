# EAI_BOX 模型与唤醒词适配设计文档

> ## ⚠️ 本文档与实际代码脱轨——请以代码为准
>
> **本文档与实际代码脱轨。本文档与实际代码脱轨。本文档与实际代码脱轨。**
>
> 本文档写于 2026-07-21（状态：待实施），此后 `aubo_dev` 代码持续演进，下列内容已与实际不符，阅读时务必以 `aubo_app/adapters/speech/` 实际源码为准：
>
> 1. **ASR "不需要修改"结论已过时**：本文档第 3～5 节结论为"VAD/ASR/TTS 不需要修改"、ASR 纯 CPU。实际代码已为 ASR 增加 GPU 显存管理（闲置约 2 秒自动卸载、归还显存），文档结论不再成立。
> 2. **唤醒词方案 A/B/C 均未落地**：本文档第 7 节推荐的三种方案（问官方、Azure 训练、Porcupine）实际一个都未实施，代码仍是原始 Azure Keyword + `wakeup_xiaoyitx.table`，识别"小e同学"系列。
> 3. **Porcupine 未引入**：本文档方案 C 详述 Porcupine 替代，但代码中**未引入** `pvporcupine`（全仓库搜索无此依赖）。
> 4. **第 8 节代码修改清单未执行**：本文档 8.1 节要求将 `real_provider.py` 唤醒词别名改为"小具同学"，实际代码别名仍为"小e同学/小艺同学/小易同学/小e/小艺/小易"，**未修改**。
>
> 如需最新实现，请直接阅读源码，**不要依据本文档做集成判断**。

> **项目**：Embodied-Intelligence  
> **版本**：v1.0  
> **最后更新**：2026-07-21  
> **状态**：待实施

---

## 目录

1. [模型总览](#1-模型总览)
2. [唤醒词模型详解](#2-唤醒词模型详解)
3. [VAD 模型详解](#3-vad-模型详解)
4. [ASR 模型详解](#4-asr-模型详解)
5. [TTS 模型详解](#5-tts-模型详解)
6. [赛事适配：需要修改的内容](#6-赛事适配需要修改的内容)
7. [唤醒词模型训练方案](#7-唤醒词模型训练方案)
8. [代码修改清单](#8-代码修改清单)
9. [验证与测试](#9-验证与测试)
10. [风险与回退](#10-风险与回退)

---

## 1. 模型总览

EAI_BOX 语音服务共使用 **4 个模型**，全部在本地离线运行：

| # | 模型 | 文件 | 大小 | 功能 | 需要修改？ |
|---|------|------|------|------|-----------|
| 1 | 唤醒词模型 | `resources/wakeup_xiaoyitx.table` | ~50 KB | 检测唤醒词"小具同学" | **是** |
| 2 | VAD 模型 | `resources/silero_vad.onnx` | ~2 MB | 判断语音起止 | 否 |
| 3 | ASR 模型 | `MODELS/asr/` (3 个 onnx + tokenizer) | ~130 MB | 语音→文字 | 否 |
| 4 | TTS 模型 | `MODELS/tts/zh/zh_CN-huayan-medium.onnx` | ~60 MB | 文字→语音 | 否 |

**结论：只需要修改唤醒词模型（第 1 个），其余 3 个模型保持原样。**

### 1.1 模型在语音链路中的位置

```
用户说话
    │
    ▼
┌──────────────────┐
│ ① 唤醒词模型     │  ← 需要修改（"小e同学" → "小具同学"）
│   Azure Keyword  │
└────────┬─────────┘
         │ 检测到唤醒词
         ▼
┌──────────────────┐
│ ② VAD 模型       │  ← 不需要修改
│   Silero ONNX    │
└────────┬─────────┘
         │ 有效语音段
         ▼
┌──────────────────┐
│ ③ ASR 模型       │  ← 不需要修改
│   Qwen3-ASR      │
└────────┬─────────┘
         │ 识别文本
         ▼
┌──────────────────┐
│ ④ TTS 模型       │  ← 不需要修改
│   Piper TTS      │
└──────────────────┘
```

### 1.2 各模型独立性

4 个模型完全独立，互不依赖：
- 替换唤醒词模型不影响 ASR/TTS
- ASR 能识别任意中文句子，与唤醒词是什么无关
- TTS 能朗读任意中文文本，与唤醒词是什么无关

---

## 2. 唤醒词模型详解

### 2.1 当前状态

| 项目 | 当前值 | 赛事要求 |
|------|--------|----------|
| 模型文件 | `resources/wakeup_xiaoyitx.table` | 同名文件，内容需更新 |
| 识别词语 | "小e同学"及变体 | **"小具同学"** |
| 引擎 | Azure Cognitive Services Speech SDK | 不变 |
| 推理方式 | 本地离线（不需要网络） | 不变 |
| 文件格式 | Azure Keyword Recognition Model (.table) | 不变 |

### 2.2 技术原理

Azure Keyword Recognition 是一个**小型专用分类器**：
- 输入：实时音频流（16kHz PCM）
- 输出：是否检测到目标关键词（二分类）
- 模型大小：~50KB（极轻量）
- 推理延迟：<100ms
- 功耗：极低，可持续运行

它**不是**通用语音识别，只判断"这段音频里有没有目标词"。

### 2.3 代码中的调用方式

```python
# 文件: aubo_app/adapters/speech/real_provider.py

import azure.cognitiveservices.speech as speechsdk

# 加载模型
model = speechsdk.KeywordRecognitionModel(
    filename="resources/wakeup_xiaoyitx.table"
)

# 创建识别器（持续监听）
recognizer = speechsdk.KeywordRecognizer()

# 阻塞等待唤醒词
result = recognizer.recognize_once_async(model).get()

if result.reason == speechsdk.ResultReason.RecognizedKeyword:
    # 唤醒成功 → 播放提示音 → 开始 ASR
    pass
```

### 2.4 唤醒后处理

唤醒后，ASR 识别的文本可能包含唤醒词前缀：

```
用户说: "小具同学，启动场景识别"
ASR 输出: "小具同学启动场景识别"
去除前缀: "启动场景识别"  ← 这才是有效指令
```

去除前缀的正则表达式：

```python
# 当前代码（需要修改）
_WAKEUP_ALIASES = ("小e同学", "小艺同学", "小易同学", "小e", "小艺", "小易")

_WAKEUP_PREFIX_PATTERN = re.compile(
    r"^(小e同学|小艺同学|小易同学|小e|小艺|小易)[，,、\s]*",
    re.IGNORECASE
)
```

---

## 3. VAD 模型详解

### 3.1 基本信息

| 项目 | 值 |
|------|-----|
| 文件 | `resources/silero_vad.onnx` |
| 引擎 | ONNX Runtime |
| 输入 | 16kHz PCM 音频 chunk（100ms = 1600 samples） |
| 输出 | 语音概率 [0.0, 1.0] |
| 阈值 | >0.5 判定为有语音 |
| 需要修改 | **否** |

### 3.2 为什么不需要修改

VAD 只判断"有没有人在说话"，不关心说的内容是什么。无论唤醒词是"小e同学"还是"小具同学"，VAD 的工作方式完全一样。

---

## 4. ASR 模型详解

### 4.1 基本信息

| 项目 | 值 |
|------|-----|
| 引擎 | Qwen3-ASR（sherpa-onnx 框架） |
| 架构 | Encoder-Decoder（Transformer） |
| 量化 | INT8 |
| 语言 | 中文 |
| 需要修改 | **否** |

### 4.2 文件组成

| 文件 | 大小 | 功能 |
|------|------|------|
| `conv_frontend.onnx` | ~30 MB | 卷积前端：音频波形 → 声学特征 |
| `encoder.int8.onnx` | ~80 MB | 编码器：声学特征 → 语义表示 |
| `decoder.int8.onnx` | ~20 MB | 解码器：语义表示 → 文字 token |
| `tokenizer/tokens.txt` | ~100 KB | 分词器：token ID → 汉字 |

### 4.3 为什么不需要修改

ASR 是**通用中文语音识别**模型，能识别任意中文句子。它的工作是：

```
音频 "启动场景识别" → 文字 "启动场景识别"
音频 "把红色方块放到黄色托盘上" → 文字 "把红色方块放到黄色托盘上"
```

它不关心唤醒词是什么，只负责把唤醒后录到的语音转成文字。

---

## 5. TTS 模型详解

### 5.1 基本信息

| 项目 | 值 |
|------|-----|
| 引擎 | Piper TTS（VITS 架构） |
| 模型 | `MODELS/tts/zh/zh_CN-huayan-medium.onnx` |
| 语音 | 中文女声（huayan） |
| 输出 | WAV 22050Hz mono |
| 需要修改 | **否** |

### 5.2 为什么不需要修改

TTS 是**通用中文语音合成**模型，能朗读任意中文文本。它的工作是：

```
文字 "我已就绪，请下达指令" → 语音播放
文字 "场景识别完成，这是一个厨房场景" → 语音播放
```

与唤醒词完全无关。

---

## 6. 赛事适配：需要修改的内容

### 6.1 修改总览

| 修改项 | 优先级 | 工作量 | 说明 |
|--------|--------|--------|------|
| 替换唤醒词模型文件 | **P0** | 取决于获取方式 | 核心修改 |
| 更新唤醒词别名列表 | P0 | 5 分钟 | 代码一行改动 |
| 更新前缀去除正则 | P0 | 5 分钟 | 代码一行改动 |
| 确认唤醒响应文本 | P1 | 0 | PC Agent 端已设计 |
| 验证音频硬件 | P1 | 10 分钟 | 麦克风+扬声器 |

### 6.2 不需要修改的内容

- VAD 模型和参数
- ASR 模型和参数
- TTS 模型和参数
- HTTP/WS API 接口
- 服务启动方式
- 端口和网络配置

---

## 7. 唤醒词模型训练方案

### 7.1 方案对比

| 方案 | 优先级 | 工作量 | 兼容性 | 风险 |
|------|--------|--------|--------|------|
| A. 问官方要现成模型 | **最高** | 0 | 完全兼容 | 无 |
| B. Azure Speech Studio 训练 | 中 | 30-60 分钟 | 完全兼容 | 中文支持待确认 |
| C. Porcupine 替代 | 低 | 2-3 小时 | 需改代码 | 引入新依赖 |

### 7.2 方案 A：问官方要（推荐）

**理由**：
- 赛事统一规定唤醒词为"小具同学"，所有参赛队相同
- 官方（AUBO/黑芝麻）必然已准备好对应模型
- EAI_BOX 出厂时可能已预装正确版本

**执行步骤**：
1. 调试阶段到现场后，找技术支持确认
2. 询问："唤醒词模型是否已更新为'小具同学'？"
3. 如果已更新 → 无需任何操作
4. 如果未更新 → 索要 `.table` 文件，替换到 `resources/` 目录

**验证方法**：
```bash
# SSH 登录 EAI_BOX
ssh root@<arm-ip>

# 启动语音服务
cd /home/ubuntu/aubo_dev
source .venv/bin/activate
python3 tools/arm_speech_service/server.py --provider real --host 0.0.0.0 --port 8765

# 对着麦克风说"小具同学"，观察终端是否输出唤醒日志
# 如果无反应，再说"小e同学"测试当前模型识别的是哪个词
```

### 7.3 方案 B：Azure Speech Studio 训练

**前提**：需要 Azure 账号（免费注册）

**步骤**：

1. **注册 Azure**
   - 访问 https://portal.azure.com
   - 创建 Speech Services 资源（免费层 F0：每月 5000 次）

2. **进入 Custom Keyword**
   - 访问 https://speech.microsoft.com
   - 左侧菜单 → Custom Keyword → 创建项目
   - 关键词填写：`小具同学`

3. **准备训练音频**
   - 需要 5-10 段不同人说"小具同学"的录音
   - 格式：WAV, 16kHz, 16-bit, 单声道
   - 每段 1-2 秒
   - 建议覆盖：男声、女声、快语速、慢语速、安静环境、轻微噪声

4. **上传并训练**
   - 上传音频样本
   - 点击 Train → 等待（通常 5-15 分钟）
   - 训练完成后测试准确率

5. **下载模型**
   - 下载 `.table` 文件
   - 重命名为 `wakeup_xiaoyitx.table`（保持文件名不变，避免改代码路径）

6. **部署到 EAI_BOX**
   ```bash
   # 从 PC 上传到 EAI_BOX
   scp wakeup_xiaoyitx.table root@<arm-ip>:/home/ubuntu/aubo_dev/resources/
   ```

**注意事项**：
- Azure Custom Keyword 对中文的支持需要在平台上实际确认
- 如果平台不支持中文自定义词，此方案不可行，转方案 C
- 免费层有调用次数限制，但 Keyword 模型训练不消耗调用次数

### 7.4 方案 C：Porcupine 替代（备选）

如果 Azure 不支持中文关键词训练，可以换用 Picovoice Porcupine：

**步骤**：

1. 注册 https://console.picovoice.ai（免费）
2. 上传"小具同学"音频 → 生成 `.ppn` 模型文件
3. 下载 AccessKey
4. 修改代码：

```python
# 替换 Azure Keyword 为 Porcupine
import pvporcupine

porcupine = pvporcupine.create(
    access_key="YOUR_ACCESS_KEY",
    keyword_paths=["resources/xiaojutongxue.ppn"],
    sensitivities=[0.5],
)

# 持续监听
while True:
    pcm_frame = read_microphone()  # 16kHz, 512 samples
    keyword_index = porcupine.process(pcm_frame)
    if keyword_index >= 0:
        # 唤醒成功
        break
```

**代价**：
- 需要修改 `real_provider.py` 中的唤醒检测逻辑
- 引入新依赖 `pvporcupine`
- Porcupine 免费版有并发限制（但单设备够用）

---

## 8. 代码修改清单

### 8.1 必须修改（P0）

#### 文件：`aubo_app/adapters/speech/real_provider.py`

**修改 1：唤醒词别名**

```python
# 修改前
_WAKEUP_ALIASES = ("小e同学", "小艺同学", "小易同学", "小e", "小艺", "小易")

# 修改后
_WAKEUP_ALIASES = ("小具同学", "小具")
```

**修改 2：前缀去除正则**

```python
# 修改前
_WAKEUP_PREFIX_PATTERN = re.compile(
    r"^(小e同学|小艺同学|小易同学|小e|小艺|小易)[，,、\s]*",
    re.IGNORECASE
)

# 修改后
_WAKEUP_PREFIX_PATTERN = re.compile(
    r"^(小具同学|小具)[，,、\s]*",
    re.IGNORECASE
)
```

**修改 3：模型文件路径（如果文件名改变）**

```python
# 如果新模型文件名不同，需要修改路径
# 默认路径（建议保持文件名不变）
keyword_model_path = os.environ.get(
    "AUBO_SPEECH_KEYWORD_MODEL",
    "resources/wakeup_xiaoyitx.table"  # 保持不变最省事
)
```

### 8.2 可选修改（P1）

#### 文件：PC Agent 端（我们的代码）

唤醒响应文本已在设计文档中定义：
- 唤醒后 TTS 播报："我已就绪，请下达指令"
- 这由 PC Agent 调用 `POST /v1/tts` 实现，不需要改 EAI_BOX 代码

### 8.3 不需要修改的文件

| 文件 | 原因 |
|------|------|
| `tools/arm_speech_service/server.py` | API 接口不变 |
| `aubo_app/adapters/speech/vad.py` | VAD 逻辑不变 |
| `aubo_app/adapters/speech/qwen3_asr.py` | ASR 逻辑不变 |
| `aubo_app/adapters/speech/tts_backends.py` | TTS 逻辑不变 |
| 所有模型文件（除唤醒词） | 不需要替换 |

---

## 9. 验证与测试

### 9.1 唤醒词验证

```bash
# 1. 启动服务
python3 tools/arm_speech_service/server.py --provider real --host 0.0.0.0 --port 8765

# 2. 测试唤醒（对着麦克风说）
#    说 "小具同学" → 应听到 ding 提示音
#    说 "小e同学" → 应无反应（旧词不再触发）

# 3. 测试 ASR（唤醒后说）
#    说 "小具同学，启动场景识别"
#    → ASR 应返回 "启动场景识别"（前缀已去除）
```

### 9.2 PC 端联调验证

```bash
# PC 端测试唤醒事件接收
curl --noproxy '*' -sS http://<arm-ip>:8765/health
# → {"ready": true, ...}

# 手动触发 ASR（跳过唤醒）
curl --noproxy '*' -sS \
  -H 'Content-Type: application/json' \
  -d '{"request_id":"test-001","mode":"live_capture","wakeup_required":false,"prewoken":true,"language":"zh-CN"}' \
  http://<arm-ip>:8765/v1/asr
# → 对着麦克风说话，应返回识别文本
```

### 9.3 完整链路验证

| 步骤 | 操作 | 预期结果 |
|------|------|----------|
| 1 | 说"小具同学" | 听到 ding 提示音 |
| 2 | 等待 | PC 收到 `wakeup.detected` 事件 |
| 3 | PC 调用 TTS | 听到"我已就绪，请下达指令" |
| 4 | 说"启动场景识别" | PC 收到 `asr.final`，text="启动场景识别" |
| 5 | PC 执行任务 | 机器人开始动作 |

### 9.4 边界测试

| 测试场景 | 预期行为 |
|----------|----------|
| 说"小e同学"（旧词） | 不触发唤醒 |
| 说"小具"（简称） | 触发唤醒（如果模型支持） |
| 唤醒后 30s 不说话 | 超时，重新开始监听 |
| 唤醒后说无关内容 | ASR 返回文本，PC 端匹配失败，提示重新说 |
| TTS 播报中说"小具同学" | 打断播报，重新进入唤醒流程 |
| 环境噪声较大 | 可能误唤醒或不唤醒，调整 VAD 阈值 |

---

## 10. 风险与回退

### 10.1 风险矩阵

| 风险 | 概率 | 影响 | 应对 |
|------|------|------|------|
| 官方未提供"小具同学"模型 | 低 | 高 | 方案 B 自行训练 |
| Azure 不支持中文关键词 | 中 | 中 | 方案 C Porcupine |
| 新模型误唤醒率高 | 低 | 中 | 调整灵敏度/增加确认 |
| 新模型漏唤醒（说了没反应） | 中 | 高 | 降低阈值/重新训练 |
| 现场麦克风效果差 | 中 | 高 | 调试阶段测试，必要时外接麦克风 |

### 10.2 回退策略

如果"小具同学"唤醒词模型在比赛前无法解决：

1. **文本输入备用**：向裁判申请使用文本输入（扣分但可用）
2. **旧模型临时用**：如果"小e同学"模型可用，先用它完成比赛（唤醒词不对可能扣分，但任务能执行）
3. **PC 本地唤醒**：在 PC 端用 Python 实现简单唤醒检测（不推荐，延迟高）

### 10.3 时间线建议

| 时间点 | 行动 |
|--------|------|
| 现在 | 确认 EAI_BOX 上当前模型识别的是哪个词 |
| 调试前 1 周 | 尝试方案 B（Azure 训练），确认中文支持 |
| 调试前 3 天 | 如果方案 B 不行，实施方案 C（Porcupine） |
| 调试阶段（现场） | 优先问官方要模型（方案 A） |
| 调试阶段（现场） | 无论用哪个模型，必须实际测试唤醒成功率 |

---

## 附录：文件路径速查

```
EAI_BOX 上的关键文件：

/home/ubuntu/aubo_dev/
├── resources/
│   ├── wakeup_xiaoyitx.table      ← 【需要替换】唤醒词模型
│   ├── silero_vad.onnx            ← 不动
│   ├── ding-126626.mp3            ← 不动（唤醒提示音）
│   ├── start.wav                  ← 不动
│   └── end.wav                    ← 不动
├── MODELS/
│   ├── asr/                       ← 不动（ASR 模型）
│   │   ├── conv_frontend.onnx
│   │   ├── encoder.int8.onnx
│   │   ├── decoder.int8.onnx
│   │   └── tokenizer/
│   └── tts/                       ← 不动（TTS 模型）
│       └── zh/
│           └── zh_CN-huayan-medium.onnx
└── aubo_app/adapters/speech/
    └── real_provider.py           ← 【需要修改】唤醒词别名和正则
```
