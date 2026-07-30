# 2026-07-30 冒烟联调修复

## 背景

现场无真实硬件（AUBO 机械臂、VisionMaster、AI 盒子 TTS），需通过冒烟服务在 PC 本机完成端到端联调。本次会话排查并修复了冒烟服务启动、点位越界、分布式 TTS 引用 bug、状态机回退、场景描述截断等问题，最终任务一/任务二全链路（拍照→大模型识别→TTS 播报）跑通。

## 修改文件

### 新增

- `tools/vm_smoke_server/assets/empty_pool.jpg` — VM 冒烟服务空池占位图（修复 `capture.py` 导入时 `FileNotFoundError`）。历史 stub 是 4 字节空壳 JPEG，多模态大模型无法解码；本次复制一张现有 jpeg 作为占位，后续可用 Pillow 生成标准 320×240 灰底图替换。

### 修改

- `data/waypoints.json` — 所有 `z < 0.22` 的位姿抬到 `0.30`，`x/y` 全 0 的补占位值 `0.30/-0.20`，`qw` 为 0 的补 `1.0`。原文件除 `home` 外所有观察位/采样位/安全位都是全 0，触发冒烟服务 `Z_LOWER_M=0.22` 越界保护，任务一 `goto_waypoint("scene_obs")` 直接报错。此为冒烟联调占位，上机前需重新示教。
- `.env` — `ROBOT_HOST` 从 `192.168.34.207` 改为 `127.0.0.1`，`VISION_HOST` 从 `192.168.34.209` 改为 `127.0.0.1`，对接本机冒烟服务。上机时改回真实硬件 IP。
- `deploy/linux/ai_box_dist/ai_box_client.py` — `_handle_pc_message` 三处 `self._tts_speaker` 改为全局 `_tts_speaker`。`_tts_speaker` 是模块级全局变量（`_init_voice` 用 `global _tts_speaker` 赋值），不是 `AiBoxClient` 实例属性，用 `self.` 访问会抛 `AttributeError: 'AiBoxClient' object has no attribute '_tts_speaker'`，导致 TTS 调用崩在协程里、TCP 连接保持但不再处理消息，PC 端表现为 `wait_for_tts_done` 30 秒超时无回执。
- `src/embodied_agent/agent/orchestrator.py` — `_on_asr` 中 `intent == "unknown"` 分支：播报 `not_clear.wav` 后不再回 `IDLE`，保持 `WAITING` 状态。原逻辑用户喊唤醒词后若 ASR 误识别一次（意图 unknown），状态回 `IDLE`，下一次必须重新喊唤醒词才能下指令，体验差。修复后用户可直接重新说指令。
- `src/embodied_agent/ai/prompts.py` — `SCENE_SYSTEM` 场景描述字数上限从 40 改为 120 个汉字。40 字无法完整描述任务卡 1 的 6 个物品（"白色背景上有一台笔记本电脑、一个金属齿轮、一把黑色雨伞、一个螺丝刀、一个螺母和一"被截断在"和一"）。
- `src/embodied_agent/ai/client.py` — `analyze_scene` 中 `desc` 截断阈值从 40 改为 120，与 prompt 一致。

## 新增/变更功能点

1. **VM 冒烟服务可正常启动**：补齐缺失的 `assets/empty_pool.jpg`，修复 `capture.py` 模块导入时硬读资产文件导致的崩溃。
2. **冒烟联调点位可用**：`waypoints.json` 所有拍照位抬到安全高度，避开越界保护，冒烟服务下机械臂可移动到任意观察位。
3. **分布式 TTS 链路打通**：修复盒子端 `_tts_speaker` 引用 bug，TTS 合成与播放恢复正常，`tts_finished` 回执能正常回传。
4. **唤醒词状态机优化**：意图不明时保持 `WAITING`，用户不用重复喊唤醒词。
5. **场景描述完整**：放宽字数限制，大模型返回的描述不再被硬截断。

## 冒烟服务启动方式

```powershell
# VM 冒烟服务（TCP 8000 + HTTP 9090）
uv run embodied-agent debug vm --host 127.0.0.1 --port 8000 --backend opencv

# AUBO 冒烟服务（TCP 8888 + HTTP 9091）
uv run embodied-agent debug robot --host 127.0.0.1 --port 8888

# Agent 主控
uv run embodied-agent serve
```

`.env` 关键配置（冒烟联调）：
```
ROBOT_HOST=127.0.0.1
ROBOT_PORT=8888
VISION_HOST=127.0.0.1
VISION_PORT=8000
SPEECH_MODE=distributed
VISION_BACKEND=opencv
```

## 测试结果

- 任务一（场景识别）：唤醒 → 意图判断 → 拍照（VM 冒烟服务出图）→ 大模型识别 → TTS 播报 → 回原点。全链路通过。
- 任务二（智能装配）：唤醒 → 意图判断 → 拍任务卡2 → 大模型解析装配指令 → TTS 播报 recap。全链路通过。
- TTS 播报：盒子端收到 `speak_text` 文本 → Piper TTS 合成 → `SubprocessAudioPlayer` 播放 → 回传 `tts_finished`。通过。

## 遗留问题/下一步

- [ ] `assets/empty_pool.jpg` 当前是复制的 taskcard2.jpeg，内容不对。后续用 Pillow 生成标准 320×240 灰底 "EMPTY POOL" 占位图替换（需 `uv add pillow` 或手动生成）。
- [ ] `tools/vm_smoke_server/data/smoke_images/scene_obs/` 下有 3 张杂图，CAPTURE 会循环出杂图而非 taskcard1。当前用户选择不删图，靠自定义模式上传单张图规避。上机前应清理或用 `.gitignore` 忽略杂图。
- [ ] `waypoints.json` 全部位姿是冒烟联调占位值（`0.30, -0.20, 0.30`），上机前必须重新示教。
- [ ] 盒子端 TTS 播报长文本时偶尔中途停止，疑似 Piper 合成或 `SubprocessAudioPlayer` 对长文本的处理问题，需进一步排查 `aubo_app.adapters.speech.tts_backends` 的实现。
- [ ] 盒子端 TTS 播报期间麦克风可能收到回声导致误触发 ASR，需加回声抑制或播报期间暂停麦克风。
- [ ] `.env` 的 `SPEECH_URL=http://192.168.1.101:8765` 是旧 PC 端架构遗留，分布式模式下不使用，建议清理或注释。
- [ ] `assets/` 目录应提交进仓库（或加入 `.gitignore` 并在 README 说明需手动生成），避免 clone 后缺文件。
- [ ] `deploy/linux/ai_box_dist/ai_box_client.py` 的修复需同步到 AI 盒子（本次通过 scp 传输）。后续应纳入部署流程自动化。
