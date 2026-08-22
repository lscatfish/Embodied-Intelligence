# 第三方许可清单（THIRD PARTY LICENSES）

> 本仓库以 Apache-2.0 发布（见根 `LICENSE`）。本文档汇总依赖库、运行时模型与第三方素材的许可证，供源码分发与比赛分发包合规使用。
> 许可证信息以 PyPI/GitHub 元数据为准，标注「需人工复核」的项尚未最终确认。生成日期：2026-08-22。

## 1. 依赖库（后端，uv.lock 全量）

### 1.1 直接依赖

| 包 | lock 版本 | 许可证 | 备注 |
|---|---|---|---|
| click | 8.4.2 | BSD-3-Clause | |
| fastapi | 0.139.2 | MIT | |
| loguru | 0.7.3 | MIT | |
| mujoco | 3.11.0 | Apache-2.0 | |
| numpy | 2.5.1 | BSD-3-Clause | 含 0BSD/MIT/Zlib/CC0 复合组件 |
| openai | 2.46.0 | Apache-2.0 | |
| opencv-python | 5.0.0.93 | Apache-2.0 | |
| paramiko | 5.0.0 | LGPL-2.1 | 弱 copyleft，动态链接合规 |
| psutil | 7.2.2 | BSD-3-Clause | |
| pydantic | 2.13.4 | MIT | |
| pydantic-settings | 2.14.2 | MIT | |
| pyinstaller | 6.21.0 | GPL-2.0-or-later + bootloader 例外 | 仅打包工具，例外条款允许分发非自由程序 |
| python-socketio | 5.16.3 | MIT | |
| pyyaml | 6.0.3 | MIT | |
| ruamel-yaml | 0.19.1 | MIT | |
| types-psutil | 7.2.2.20260518 | Apache-2.0 | |
| uvicorn | 0.51.0 | BSD-3-Clause | |
| watchdog | 6.0.0 | Apache-2.0 | |
| websockets | 16.1.1 | BSD-3-Clause | |
| **piper-tts** | 1.5.0 | **GPL-3.0-or-later** | 🔴 强 copyleft，见第 4 节；PyPI 发布者为 OHF-voice（上游 rhasspy/piper 仓库为 MIT，**需人工复核**实际合规口径） |
| **azure-cognitiveservices-speech** | 1.51.0 | **专有许可** | 🔴 微软闭源 SDK，重分发受 EULA 约束，见第 4 节 |
| httpx | 0.28.1 | BSD-3-Clause | speech |
| onnxruntime-gpu | 1.24.4 | MIT | speech |
| scikit-learn | 1.9.0 | BSD-3-Clause | speech |
| scipy | 1.18.0 | BSD-3-Clause | speech；捆绑 libgfortran（GPL-3.0+GCC 例外）/ libquadmath（LGPL-2.1）运行时 |
| sherpa-onnx | 1.13.0 | Apache-2.0 | speech；KWS/ASR 推理引擎 |
| sounddevice | 0.5.5 | MIT | speech |

dev 组依赖（aiohttp Apache-2.0 AND MIT、filelock MIT、mypy MIT、pytest 系 MIT、ruff MIT、pytest-asyncio Apache-2.0、pytest-cov MIT、pytest-timeout MIT、pytest-xdist MIT）均为宽松许可，不随产品分发。

### 1.2 间接依赖（copyleft 相关项）

| 包 | 许可证 | 备注 |
|---|---|---|
| bidict | MPL-2.0 | 文件级 copyleft，不改动其文件不传染 |
| certifi | MPL-2.0 | 同上 |
| pathspec | MPL-2.0 | 同上 |
| tqdm | MPL-2.0 AND MIT | 双许可，可按 MIT 使用 |
| pyinstaller-hooks-contrib | Apache-2.0（分类器另标 GPLv2） | **需人工复核** |
| azure-core / fsspec / mypy-extensions | PyPI 未标注 | **需人工复核** |

其余间接依赖（约 60 项）均为 MIT / BSD / Apache / PSF 等宽松许可，无 copyleft 风险。

## 2. 前端依赖（gui/frontend）

全部为 MIT，无风险：vue 3.5.40、vue-router 4.6.4、vue-i18n 9.14.4、socket.io-client 4.8.3；dev：vite 6.4.3、@vitejs/plugin-vue、vitest、@vue/test-utils、jsdom。

## 3. 模型与素材

### 3.1 运行时获取的第三方模型（不入库，部署/运行时下载）

| 模型 | 位置 | 许可证 | 来源 |
|---|---|---|---|
| sherpa-onnx KWS zipformer（"小具同学"唤醒） | `kws/sherpa-onnx-*/` | Apache-2.0 | ModelScope pkufool/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01（与模型自带 README 一致） |
| sherpa-onnx ASR 模型 | `speech_models/asr/` | **需人工复核**（sherpa-onnx 生态通常 Apache-2.0） | 见 speech/AGENTS.md |
| piper TTS 语音（zh_CN-huayan-medium 等） | `speech_models/tts/` | **需人工复核**（在线未查到 license 字段） | rhasspy/piper voices |
| silero VAD | `speech_models/speech_resources/` | **需人工复核**（通常 MIT） | silero |
| Azure 唤醒表 | `speech_models/speech_resources/` | **需人工复核** | 微软 |

### 3.2 随仓分发的自产素材（本项目自有，随 Apache-2.0 发布）

- `assets/speech/*.wav`：8 个预合成播报语音（piper 合成产物）
- `tests/embodied_agent/data/kws_samples/`：唤醒词评测样本（自录音）
- `tests/` 下其余测试数据（现场拍摄照片等）

## 4. 分发边界与合规说明

**随仓分发（Apache-2.0 覆盖）**：全部源码（src/、deploy/ 盒端副本、tools/、kws/ 脚本、tests/）、自产素材（见 3.2）、gui 前端构建产物。

**不在分发内（gitignore，运行时获取）**：`speech_models/`、kws 模型目录、`kws/train_data/`、`赛事文件/`（第三方手册）、`runtime_config/`、`data/`、`hardware_refs/aubo_dev/`。

**🔴 专项合规项**：

1. **piper-tts（GPL-3.0-or-later）**：随安装包/分发包分发即触发 GPL 源码提供义务。应对选项：① 仅作独立进程外部调用且不随包分发其代码；② 打包分发时随包附其源码获取声明；③ 评估替换为上游 MIT 版 rhasspy/piper。**需人工复核** PyPI 版（OHF-voice）与上游的实际许可关系。
2. **azure-cognitiveservices-speech（专有）**：重分发受微软 EULA 约束，分发前须复核条款；通常做法是声明为运行时依赖、不并入自产二进制。
3. **pyinstaller（GPL-2.0 + bootloader 例外）**：作为打包工具使用，例外条款明确允许分发非自由程序；保留版权/例外声明即可。
4. **LGPL/MPL 弱 copyleft（paramiko、bidict、certifi、pathspec）**：动态链接/不改动其文件即合规；随包附许可证声明即可。
5. **scipy 捆绑运行时**（libgfortran/libquadmath）：GCC 运行时例外，通常可接受。

## 5. 需人工复核清单

- piper-tts PyPI（OHF-voice）GPL 版与上游 MIT 版的实际合规口径
- azure-cognitiveservices-speech 分发 EULA 条款
- piper 语音模型（zh_CN-huayan-medium）许可证
- silero VAD、Azure 唤醒表许可证
- pyinstaller-hooks-contrib（Apache-2.0 与 GPLv2 分类器并存）
- azure-core / fsspec / mypy-extensions（PyPI 未标注）

> 复核完成后请更新本文档，勿留「需人工复核」悬项进入正式发布。
