# 第三方许可清单（THIRD PARTY LICENSES）

> 本仓库以 Apache-2.0 发布（见根 `LICENSE`）。本文档按**分发边界**分三类说明第三方许可，供源码分发与比赛分发包合规使用。
> 许可证信息经 PyPI 元数据与 GitHub/官方仓库核实（2026-08-22）。

## 0. 三类边界（先读这段）

| 类别 | 内容 | 许可义务 |
|---|---|---|
| **A. 仓库内分发物** | 全部源码（src/、deploy/、tools/、kws/ 脚本、tests/）+ 自产素材（assets/speech wav、自录音样本）+ 前端构建产物 | 受本项目 Apache-2.0 约束，随仓分发无需额外动作 |
| **B. 安装期依赖** | PyPI 安装的第三方库（pip/uv 从镜像拉取，不随源码仓库分发） | 源码分发（GitHub 仓库）无义务；**打包成独立二进制/安装包分发时**须附第三方声明，GPL 项见第 4 节 |
| **C. 模型与素材（运行时）** | 语音/唤醒模型文件，全部 gitignore 不入库，部署时自备或运行时下载 | 不随仓分发、不随包分发，仅内部部署使用，无再分发义务；来源与许可仅为记录 |

## 1. 依赖库（B 类，uv.lock 全量 110 包 + 前端）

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
| pyinstaller | 6.21.0 | GPL-2.0-or-later + bootloader 例外 | 仅构建期打包工具，例外条款允许分发非自由程序 |
| python-socketio | 5.16.3 | MIT | |
| pyyaml | 6.0.3 | MIT | |
| ruamel-yaml | 0.19.1 | MIT | |
| types-psutil | 7.2.2.20260518 | Apache-2.0 | |
| uvicorn | 0.51.0 | BSD-3-Clause | |
| watchdog | 6.0.0 | Apache-2.0 | |
| websockets | 16.1.1 | BSD-3-Clause | |
| **piper-tts** | 1.5.0 | **GPL-3.0-or-later** | 🔴 见第 4 节；PyPI 由 OHF-voice/piper1-gpl 发布（GitHub 已核实 GPL-3.0；上游 rhasspy/piper 仓库为 MIT，但本项目安装的 PyPI 包即 GPL 版） |
| **azure-cognitiveservices-speech** | 1.51.0 | **专有许可** | 🔴 见第 4 节；PyPI 分类器 "License :: Other/Proprietary License" |
| httpx | 0.28.1 | BSD-3-Clause | speech |
| onnxruntime-gpu | 1.24.4 | MIT | speech |
| scikit-learn | 1.9.0 | BSD-3-Clause | speech |
| scipy | 1.18.0 | BSD-3-Clause | speech；捆绑 libgfortran（GPL-3.0+GCC 例外）/ libquadmath（LGPL-2.1）运行时 |
| sherpa-onnx | 1.13.0 | Apache-2.0 | speech；KWS/ASR 推理引擎 |
| sounddevice | 0.5.5 | MIT | speech |

dev 组依赖（aiohttp、filelock、mypy、pytest 系、ruff、pytest-asyncio、pytest-cov、pytest-timeout、pytest-xdist）均为宽松许可，仅开发期使用，不随产品分发。

### 1.2 间接依赖（copyleft 相关项）

| 包 | 许可证 | 核实方式 | 备注 |
|---|---|---|---|
| bidict | MPL-2.0 | PyPI | 文件级 copyleft，不改动其文件不传染 |
| certifi | MPL-2.0 | PyPI | 同上 |
| pathspec | MPL-2.0 | PyPI | 同上 |
| tqdm | MPL-2.0 AND MIT | PyPI | 双许可，可按 MIT 使用 |
| pyinstaller-hooks-contrib | hooks: GPL-2.0-or-later / runtime hooks: Apache-2.0 | GitHub LICENSE 文件 | 仅构建期使用，不进入打包产物，低风险 |
| azure-core | MIT | GitHub LICENSE 文件 | |
| fsspec | BSD-3-Clause | GitHub | |
| mypy-extensions | MIT | GitHub LICENSE 文件 | |

其余间接依赖（约 60 项）均为 MIT / BSD / Apache / PSF 等宽松许可，无 copyleft 风险。

## 2. 前端依赖（B 类，gui/frontend）

全部为 MIT，无风险：vue 3.5.40、vue-router 4.6.4、vue-i18n 9.14.4、socket.io-client 4.8.3；dev：vite 6.4.3、@vitejs/plugin-vue、vitest、@vue/test-utils、jsdom。

## 3. 模型与素材（C 类，不随仓分发）

### 3.1 第三方模型（全部 gitignore 不入库；部署时经 `deploy/remote_deploy.py` 同步到 EAI_BOX，属内部使用）

| 模型 | 位置 | 许可证 | 核实方式 | 备注 |
|---|---|---|---|---|
| sherpa-onnx KWS zipformer（"小具同学"唤醒） | `kws/sherpa-onnx-*/` | Apache-2.0 | kws/README + ModelScope | pkufool/sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01 |
| sherpa-onnx ASR 模型 | `speech_models/asr/` | Apache-2.0 | sherpa-onnx 生态统一许可（k2-fsa） | 与 KWS 同源仓库 |
| piper TTS 语音模型（zh_CN-huayan-medium 等） | `speech_models/tts/` | MIT | HuggingFace rhasspy/piper-voices 页面标注 "License: mit" | |
| silero VAD | `speech_models/speech_resources/` | MIT | GitHub snakers4/silero-vad | |
| Azure 唤醒表 | `speech_models/speech_resources/` | 微软素材，**不随仓分发** | — | 本项目仅使用 azure SDK 代码（B 类），未将任何 Azure 模型/素材纳入仓库或分发包 |

> 说明：本项目只使用 `azure-cognitiveservices-speech` SDK 的**代码**能力，未把 Azure 模型文件纳入仓库（speech_models/ 整体 gitignore）；仓库内无任何 Azure 模型资产，因此模型侧无许可义务。

### 3.2 随仓分发的自产素材（A 类，随 Apache-2.0 发布）

- `assets/speech/*.wav`：8 个预合成播报语音（piper 合成产物）
- `tests/embodied_agent/data/kws_samples/`：唤醒词评测样本（自录音）
- `tests/` 下其余测试数据（现场拍摄照片等）

## 4. 合规说明

**A 类（仓库内）**：全部随 Apache-2.0 发布，无额外动作。

**B 类（依赖）——仅"打包成独立二进制/安装包分发"时触发**：

1. **piper-tts（GPL-3.0-or-later）**：PyInstaller 打包会把其代码嵌入产物，触发 GPL 源码提供义务。应对：① 打包分发时随包附其源码获取声明（指向 OHF-voice/piper1-gpl）；② 或改独立进程外部调用；③ 或评估换上游 MIT 版 rhasspy/piper。**纯源码分发（GitHub）无此义务**。
2. **azure-cognitiveservices-speech（专有）**：作为 SDK 依赖使用（安装/调用）为微软允许的正常用法；**重分发 SDK 本体**（如打包进独立安装包）须按微软条款核实，建议打包时排除或以安装期依赖声明。**需人工确认**：本比赛分发包是否包含 PyInstaller 打包产物及其分发形式。
3. **pyinstaller（GPL-2.0 + bootloader 例外）**：仅构建期使用，例外条款明确允许分发非自由程序；保留版权/例外声明即可。
4. **LGPL/MPL 弱 copyleft（paramiko、bidict、certifi、pathspec）**：动态链接/不改动其文件即合规；随包附许可证声明即可。
5. **scipy 捆绑运行时**（libgfortran/libquadmath）：GCC 运行时例外，通常可接受。

**C 类（模型）**：不随仓、不随包分发，仅内部部署使用，无再分发义务；若未来把模型文件对外分发，需按上表各自许可（均为宽松许可，附声明即可）。

## 5. 需人工确认项（已尽力核实，仅剩真正需要人拍板的）

1. **比赛分发包形式**：是否包含 PyInstaller 打包产物？若包含并对外分发，piper-tts GPL 需按第 4 节处理（附源码获取声明），azure SDK 需确认重分发条款。
2. **版权归属行**：`LICENSE`（Apache-2.0 正文）未含版权声明——如需在 NOTICE 或 README 中声明版权归属，请指定版权人名称与年份。

> 其余此前标注"需人工复核"项（piper 语音模型、silero VAD、fsspec、mypy-extensions、azure-core、pyinstaller-hooks-contrib）均已于 2026-08-22 在线核实并填入上表。
