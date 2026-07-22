# Porcupine 唤醒词训练指南

本指南说明如何在 Picovoice Console 上训练“小具同学”唤醒词模型，并部署到本项目的语音服务中。

## 前置条件

- 可以访问 https://console.picovoice.ai/
- 一个邮箱账号（免费注册）
- 5~10 段“小具同学”的录音（WAV，16kHz，16-bit，单声道，每段 1~2 秒）

## 步骤 1：注册 Picovoice 账号

1. 打开 https://console.picovoice.ai/
2. 点击 **Sign Up**，用邮箱注册
3. 登录后进入控制台

## 步骤 2：获取 AccessKey

1. 在控制台右上角找到 **AccessKey**
2. 复制这串密钥，后面代码里会用到
3. **不要公开分享这个 AccessKey**

## 步骤 3：创建 Porcupine 唤醒词模型

1. 在控制台左侧菜单选择 **Porcupine**
2. 点击 **Create Wake Word** 或 **Train Model**
3. 语言选择：**Chinese (Mandarin)** 或 **Multilingual**（视平台选项而定）
4. 唤醒词文本填写：

   ```
   小具同学
   ```

5. 平台会要求上传训练音频。准备以下样本：

   - 5~10 段不同人说“小具同学”的录音
   - 格式：WAV，16kHz，16-bit，单声道
   - 每段时长：1~2 秒
   - 建议覆盖：男声、女声、正常语速、稍快语速、安静环境

6. 上传完成后点击 **Train**
7. 等待训练完成（通常 5~15 分钟）

## 步骤 4：下载模型文件

1. 训练完成后，点击 **Download**
2. 下载的文件类似：

   ```
   xiaojutongxue_zh.ppn
   ```

   或

   ```
   xiaojutongxue_zh_linux_v3_0_0.ppn
   ```

3. 重命名为：

   ```
   wakeup_xiaojutongxue.ppn
   ```

## 步骤 5：放置到项目目录

将下载的 `.ppn` 文件放到项目根目录的 `resources/` 文件夹下：

```
resources/
├── wakeup_xiaojutongxue.ppn
├── silero_vad.onnx
└── ...
```

如果 `resources/` 目录不存在，先创建它。

## 步骤 6：配置环境变量

在 `.env` 文件或运行命令前设置：

```bash
export AUBO_SPEECH_PORCUPINE_KEYWORD_PATH=resources/wakeup_xiaojutongxue.ppn
export AUBO_SPEECH_PORCUPINE_ACCESS_KEY=你的AccessKey
export AUBO_SPEECH_PORCUPINE_SENSITIVITY=0.5
```

Windows PowerShell：

```powershell
$env:AUBO_SPEECH_PORCUPINE_KEYWORD_PATH="resources/wakeup_xiaojutongxue.ppn"
$env:AUBO_SPEECH_PORCUPINE_ACCESS_KEY="你的AccessKey"
$env:AUBO_SPEECH_PORCUPINE_SENSITIVITY="0.5"
```

## 步骤 7：验证唤醒词

### 在 PC 上启动语音服务

```bash
embodied-agent speech pc
```

### 在 EAI_BOX 上启动音频桥接

```bash
export AUBO_SPEECH_PC_HOST=你的PC_IP
embodied-agent speech eai-bridge
```

### 测试

1. 对着 EAI_BOX 的麦克风说“小具同学”
2. 观察 PC 端日志是否输出 `wakeup.detected`
3. 也可以用一个简单的 Python 脚本直接测试 Porcupine：

```python
import pvporcupine

porcupine = pvporcupine.create(
    access_key="你的AccessKey",
    keyword_paths=["resources/wakeup_xiaojutongxue.ppn"],
    sensitivities=[0.5],
)

print(f"sample_rate={porcupine.sample_rate}, frame_length={porcupine.frame_length}")
porcupine.delete()
```

## 步骤 8：灵敏度调优

如果发现：

- **漏唤醒**（说了没反应）：把 `AUBO_SPEECH_PORCUPINE_SENSITIVITY` 从 `0.5` 提高到 `0.7`
- **误唤醒**（没人说也触发）：把灵敏度从 `0.5` 降低到 `0.3`

建议在现场实际环境中调试，找到最佳值。

## 常见问题

### Q1: Picovoice 控制台没有中文选项怎么办？

尝试选择 **Multilingual** 或 **Other**。如果确实不支持中文自定义唤醒词，需要改用其他方案，例如 OpenWakeWord 或用 ASR 做软件唤醒。

### Q2: 训练音频必须自己录吗？

不一定。Picovoice 有些模型支持仅输入文本就能生成（text-only）。但如果平台要求上传音频，就需要自己准备。

### Q3: `.ppn` 文件可以在不同平台通用吗？

不一定。Picovoice 的 `.ppn` 模型有时分平台（x86_64、arm、Linux、Windows）。如果 PC 和 EAI_BOX 架构不同，可能需要分别下载对应平台的模型。

### Q4: 免费账号有什么限制？

- 免费账号有设备数量限制
- 单台比赛设备使用通常足够
- 商业用途需要购买授权

## 下一步

唤醒词模型到位后，继续准备：

1. ASR 模型 `MODELS/asr/`
2. TTS 模型 `MODELS/tts/zh/zh_CN-huayan-medium.onnx`
3. VAD 模型 `resources/silero_vad.onnx`
4. 在真实硬件上联调
