# 第三方许可清单（THIRD PARTY LICENSES）

> 本仓库以 Apache-2.0 发布（见根 `LICENSE`）。本文档按**分发边界**分三类说明第三方许可，供源码分发与比赛分发包合规使用。
> 许可证信息经 PyPI 元数据与 GitHub/官方仓库核实（2026-08-22）；2026-09-02 追加 native sidecar wheel 涉及的 NVIDIA 组件（§3.5）与海康机器人 MVS SDK 外部运行时（§3.6）。

## 0. 三类边界（先读这段）

| 类别 | 内容 | 许可义务 |
|---|---|---|
| **A. 仓库内分发物** | 全部源码（src/、deploy/、tools/、kws/ 脚本、tests/）+ 自产素材（assets/speech wav、自录音样本）+ 前端构建产物 | 受本项目 Apache-2.0 约束，随仓分发无需额外动作 |
| **B. 安装期依赖** | PyPI 安装的第三方库（pip/uv 从镜像拉取，不随源码仓库分发） | 源码分发（GitHub 仓库）无义务；**打包成独立二进制/安装包分发时**须附第三方声明，GPL 项见第 4 节 |
| **C. 模型与素材（运行时）** | 语音/唤醒模型文件，全部 gitignore 不入库，部署时自备或运行时下载 | 不随仓分发、不随包分发，仅内部部署使用，无再分发义务；来源与许可仅为记录 |
| **D. 外部硬件 SDK** | 操作员在运行主机独立安装的厂商 SDK；仓库仅动态加载其 Python 封装与动态库 | 不随仓、不随包分发；使用与后续再分发均受厂商随 SDK 提供的许可约束 |

## 1. 依赖库（B 类，uv.lock 全量 113 包 + 前端）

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
| onnxruntime-gpu | 1.24.4 | MIT | speech；另 piper-tts 依赖 CPU 版 onnxruntime（1.27.0，同 MIT） |
| scikit-learn | 1.9.0 | BSD-3-Clause | speech |
| scipy | 1.18.0 | BSD-3-Clause | speech；捆绑 libgfortran（GPL-3.0+GCC 例外）/ libquadmath（LGPL-2.1）运行时 |
| sherpa-onnx | 1.13.0 | Apache-2.0 | speech；KWS/ASR 推理引擎 |
| sounddevice | 0.5.5 | MIT | speech |
| playwright | 1.62.0 | Apache-2.0 | webgl；浏览器自动化（仿真 WebGL 渲染截图/测试），运行期下载浏览器到用户缓存，不随仓分发 |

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

顶层依赖全部为宽松许可，无 copyleft：vue 3.5.40（MIT）、vue-router 4.6.4（MIT）、vue-i18n 9.14.4（MIT）、socket.io-client 4.8.3（MIT）；dev：vite 6.4.3（MIT）、@vitejs/plugin-vue 5.2.4（MIT）、vitest 4.1.10（MIT）、@vue/test-utils 2.4.11（MIT）、jsdom 29.1.1（MIT）。传递依赖（node_modules 全量）均为 MIT/ISC/BSD-2/3/BlueOak-1.0/CC0/Apache-2.0 等宽松许可，无 copyleft 风险。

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

### 3.3 随仓分发的第三方前端库（A 类，vendor three.js 生态，保留各自 MIT 许可）

仿真器 Web 面板/出图页无构建、无 npm，three.js 生态以 ES module 直接 vendor 到
`src/simulator/web/static/vendor/`（**已 git 跟踪入库，clone 即有**；2026-08-24 随路径
追踪出图引擎升级扩充，获取方式见 `src/simulator/web/README.md`）。属第三方代码随仓
分发——**不并入 Apache-2.0**，各自保留 MIT 许可与版权声明（vendor 目录内 LICENSE /
文件头版权即满足 MIT 署名义务）：

| 库 | 版本 | 许可证 | 备注 |
|---|---|---|---|
| three.js | r185 | MIT | 主件 `three.module.min.js` + 核心件 `three.core.min.js`（r185 起主件的同目录依赖）+ examples 的 `OrbitControls.js` / `Pass.js`；Copyright 2010-2026 Three.js Authors |
| three-gpu-pathtracer | 0.0.24 | MIT | 作者 Garrett Johnson（GitHub `gkjohnson`，同名仓库）；vendor 源码入库分发 `src/simulator/web/static/vendor/three-gpu-pathtracer/`（src/ 全树 + LICENSE） |
| three-mesh-bvh | 0.9.14 | MIT | 同作者（gkjohnson）同许可同形式；`src/simulator/web/static/vendor/three-mesh-bvh/`（src/ 全树 + LICENSE） |

### 3.4 随仓分发的渲染探针第三方代码（A 类）

| 库 | 版本 | 许可证 | 备注 |
|---|---|---|---|
| NVIDIA Image Scaling | 1.0.3 | MIT | 随生产 sidecar wheel 保留在 `native/simulator_optix/third_party/nis/`（官方配置、系数、算法头与许可；#914 引入 → #924 迁入 native 包），不进入 `src/`；MIT 全文随 wheel 分发（`.dist-info/licenses/THIRD_PARTY_LICENSES.txt`） |

### 3.5 生产 sidecar wheel 涉及的 NVIDIA 组件（`native/simulator_optix/`）

`embodied-simulator-optix` 原生扩展（`_native`）构建/链接层面的 NVIDIA 组件。**OptiX SDK 为 NVIDIA 专有免费许可（非开源）**，CUDA 为 NVIDIA EULA；两者均**不随仓库分发**，声明随 wheel 分发（`native/simulator_optix/THIRD_PARTY_LICENSES.txt` → `.dist-info/licenses/`）：

| 组件 | 使用方式 | 许可证 | 分发边界与声明 |
|---|---|---|---|
| NVIDIA OptiX SDK 9.1.0 | 构建期 API 头文件编译链接；wheel 不含 SDK 文件 | **NVIDIA 专有免费许可**（Software Developer Kits, Samples and Tools License Agreement, with distribution rights，即 OptiX End User License） | 不随仓库/wheel 分发；运行期依赖驱动自带 `optix.64.dll`；按 EULA 2.1(v) 保留 NVIDIA 专有声明 |
| NVIDIA CUDA Toolkit 12.9 | CUDA runtime（`cudart_static.lib`）**静态链接**进 `_native` 扩展 | NVIDIA EULA（Software License Agreement + CUDA Supplement） | EULA Attachment A 允许再分发 CUDA Runtime；静态链接已并入二进制，wheel 不含 Toolkit 文件；保留 NVIDIA EULA 声明 |

### 3.6 海康机器人 MVS SDK 外部运行时（D 类）

MVS 直连采图适配器只在运行时从用户已安装的 SDK 加载 `MvCameraControl_class.py` 与
`MvCameraControl.dll`，仓库、Python 依赖锁和分发包均不包含厂商文件。开发机实测版本为
MVS SDK Development 4.8.1.2；厂商安装目录中的
`License/CLIENT_MVS_Win_license_notice.txt` 列出了 SDK 所含开源组件及相应许可。部署机器须
自行安装与相机兼容的 MVS SDK，并遵守安装包随附许可；若未来将 SDK 文件并入项目发行物，
必须在分发前重新审查厂商条款及其中第三方组件的声明义务。

### 3.7 官方赛事文件誊录（版权引用，非开源组件）

`docs/` 下的赛题任务书誊录（赛题任务书 .md 与全国总决赛任务书说明 .md/.docx）及
`docs/assets/taskbook/` 配图，为**公开赛事文件的内容转录，版权归赛事主办方所有**；
收入本仓库仅作项目需求背景引用（各文件头部已附版权注明），不作为本项目开源许可
（Apache-2.0）的一部分再授权。

## 4. 合规说明

**A 类（仓库内）**：自产代码/素材随 Apache-2.0 发布，无额外动作；随仓分发的第三方 vendor（three.js 生态，§3.3；NVIDIA Image Scaling，§3.4）**各自保留 MIT 许可**，由 vendor 目录内 LICENSE/版权头满足署名义务。

**sidecar wheel（`embodied-simulator-optix`）**：该发行物随 `.dist-info/licenses/` 附带自身 Apache-2.0 `LICENSE`、`NOTICE` 与 `THIRD_PARTY_LICENSES.txt`（NIS MIT 全文 + OptiX/CUDA 声明，见 §3.5）。分发该 wheel 时无需再额外动作；`uv build` 产物即含上述声明。

**B 类（依赖）——本项目为纯源码开源（GitHub 仓库），不打包发布独立二进制/安装包**，安装期依赖由用户侧 `uv sync` 从镜像拉取，仓库不重新分发依赖代码，因此 piper-tts（GPL-3.0）与 azure SDK（专有）均**不触发再分发义务**。仅作记录：

1. **piper-tts（GPL-3.0-or-later）**：PyPI 由 OHF-voice/piper1-gpl 发布。若未来打包分发，其代码将嵌入产物并触发 GPL 源码提供义务（应对：附源码获取声明 / 独立进程调用 / 换上游 MIT 版）。
2. **azure-cognitiveservices-speech（专有）**：作为 SDK 依赖安装/调用为微软允许的正常用法；若未来重分发 SDK 本体需按微软条款核实。
3. **pyinstaller（GPL-2.0 + bootloader 例外）**：仅构建期使用，例外条款允许分发非自由程序；保留声明即可。
4. **LGPL/MPL 弱 copyleft（paramiko、bidict、certifi、pathspec）**：动态链接/不改动其文件即合规。
5. **scipy 捆绑运行时**（libgfortran/libquadmath）：GCC 运行时例外，通常可接受。

**C 类（模型）**：不随仓、不随包分发，仅内部部署使用，无再分发义务；若未来把模型文件对外分发，需按上表各自许可（均为宽松许可，附声明即可）。

**D 类（外部硬件 SDK）**：MVS SDK 由运行主机独立安装，本仓库仅动态调用，不重新分发；
项目发行物不得复制 `MvImport`、`MvCameraControl.dll` 或 MVS 安装目录中的其他文件，除非先完成厂商许可复核。

## 5. 已闭环确认（2026-08-22）

1. **分发包形式**：已确认——纯源码开源，不打包发布独立二进制，B 类 GPL/专有依赖义务不触发。
2. **版权归属**：已落档——`NOTICE` 文件声明 `Copyright 2026 The Embodied-Intelligence Contributors`，README License 章节同步引用。

**2026-09-02 追加确认**：
3. **sidecar wheel 第三方声明**：已落档——`embodied-simulator-optix` wheel 内附自身 Apache-2.0 LICENSE/NOTICE 与 THIRD_PARTY_LICENSES.txt（NIS MIT 全文 + OptiX/CUDA 声明，§3.5），经 `uv build` 实测进入 `.dist-info/licenses/`。
4. **OptiX/CUDA 性质**：已核实——OptiX SDK 为 NVIDIA 专有免费许可（非开源，仅构建期链接、文件不随包分发，运行期依赖驱动自带 `optix.64.dll`）；CUDA runtime 静态链接由 EULA Attachment A 明确允许。
5. **全量依赖审计**：已闭环——对照 `uv.lock`（115 包）与前端 node_modules 全量扫描：非宽松项（GPL/专有/LGPL/MPL，§1.1/§1.2/§4）逐一核实无遗漏；`playwright`（webgl 直接依赖，Apache-2.0）与 `onnxruntime`（piper-tts 传递，MIT）已补入 §1.1；vendor three.js 生态（§3.3）版本/许可与目录实测一致；deploy/linux 仅用标准库与已列依赖；前端传递依赖全宽松。

> 此前"需人工复核"项均已核实并填入第 1~3 节表格，无遗留悬项。若未来改变分发形式（打包发布/分发模型文件），须回到第 4 节逐项复核。

**2026-09-30 开源前复审**：
6. **依赖零漂移**：文档 §1.1 版本与 `uv.lock`（113 条目）脚本比对零差异；METADATA 无
   License 字段的 6 项（PyOpenGL/annotated-types/colorama/etils/loguru/simple-websocket）
   经 classifiers 实证全为 BSD/MIT/Apache 宽松许可，属 §1.2 概括涵盖。
7. **前端与 vendor 复核**：node_modules 123 包扫描无 copyleft（license 字段缺省的
   xmlhttprequest-ssl 本地 LICENSE 文件为 MIT 风格）；vendor three r185 /
   three-gpu-pathtracer 0.0.24 / three-mesh-bvh 0.9.14 与文档 §3.3 一致，主件文件头
   SPDX MIT 实证在场。
8. **官方赛事文件**：任务书誊录与配图加版权来源注明并立 §3.7（版权引用、非开源组件，
   不随 Apache-2.0 再授权）。
9. **开源泄漏扫描**：全仓 tracked 文本五维扫描（IP/凭据/个人信息/本机路径/专有内容）——
   无真实凭据、无个人信息、无公网 IP（全部为 RFC1918 私网段的功能默认值或历史日志）；
   deploy 两个 `.env` 的现场 IP 已占位化（部署脚本整行 patch 不受影响）。

**2026-10-01 例行复审（skill: sync-third-party-licenses）**：
10. **依赖零漂移**：`uv.lock` 113 第三方条目 + 2 自产 editable（embodied-agent /
    embodied-simulator-optix），§1.1 28 项版本脚本比对零差异；dist-info 实测 113 包
    METADATA，无 License 字段 8 项与 §1.2/§5.6 记录一致；§1.2 copyleft 项
    （bidict/certifi/pathspec/tqdm/pyinstaller-hooks-contrib 等）与 lock 版本吻合。
11. **前端与 vendor 复核**：package-lock 顶层版本与 §2 完全一致；node_modules 123 顶层
    包全宽松；vendor three r185（README 固定 0.185.0）/ three-gpu-pathtracer 0.0.24 /
    three-mesh-bvh 0.9.14 与 §3.3 一致，主件 SPDX MIT 头与两子库 LICENSE 文件实证在场
    （examples 文件与官方 npm 分发逐字一致，无头属上游形态）。
12. **native 与散落复核**：NIS v1.0.3（licence.txt 在场）、OptiX 9.1.0 / CUDA 12.9 声明
    与 §3.5 一致，wheel 声明文件（LICENSE/NOTICE/THIRD_PARTY_LICENSES.txt）齐全；
    deploy/linux 仅用标准库与已列依赖，kws 无第三方代码。
13. **SPDX 声明复查**：全仓非 vendor 源码缺头清零；修复 3 处缺口——`test_recheck_known_plane.py`
    标识符拼写错（`SPDX-License-License:` → `SPDX-License-Identifier:`）、
    `tools/task2_verify/__init__.py` 空文件补头、`.githooks/symlink-repair.sh` 补头；
    无新增第三方组件，无需改动 §1~§4。
