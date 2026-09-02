# 2026-09-02 native sidecar wheel 第三方许可声明补齐 + OptiX/CUDA 合规记录

## 背景

审计 `embodied-simulator-optix` wheel 发现：打包产物只有包文件与 dist-info 元数据，**未附带任何第三方许可**——NIS（MIT）的 licence.txt 在源码树但未进 wheel，OptiX SDK/CUDA 无任何声明。`docs/THIRD_PARTY_LICENSES.md` 也只有 NIS 条目，缺 OptiX/CUDA。

## 变更内容

- **`native/simulator_optix/` 新增 wheel 分发许可**：
  - `LICENSE`（Apache-2.0 全文，与根 LICENSE 一致）
  - `NOTICE`（版权 + 指向第三方声明）
  - `THIRD_PARTY_LICENSES.txt`（NIS v1.0.3 MIT 全文 + OptiX SDK/CUDA 使用声明）
- **`pyproject.toml`**：`[tool.scikit-build] wheel.license-files = ["LICENSE", "NOTICE", "THIRD_PARTY_LICENSES.txt"]`
- **`docs/THIRD_PARTY_LICENSES.md`**：新增 §3.5（OptiX SDK 专有免费许可、CUDA 静态链接），NIS 备注补 wheel 声明，§4/§5 同步更新
- **`native/AGENTS.md`**：目录地图补三个文件 + wheel 分发合规注记

## 关键核实（本地权威来源）

- **OptiX SDK 9.1.0**：非开源——`Software Developer Kits, Samples and Tools License Agreement (with distribution rights)`（`OptiX_EndUserLicense.pdf`）；仅构建期链接，wheel 不含 SDK 文件，运行期依赖驱动自带 `optix.64.dll`；EULA 2.1(v) 要求保留 NVIDIA 专有声明
- **CUDA Toolkit 12.9**：EULA Attachment A 明确允许再分发 CUDA Runtime（含 `cudart_static.lib`，静态链接合规）；静态链接已并入二进制，wheel 不含 Toolkit 文件

## 测试结果

- `uv build` 重建 wheel，解压验证 `.dist-info/licenses/` 含 LICENSE / NOTICE / THIRD_PARTY_LICENSES.txt，内容完整
- METADATA `License-Expression: Apache-2.0` 不变；无逻辑变更

## 遗留 / 下一步

- 若未来 wheel 新增第三方组件（如 OptiX SDK 升级、新 CUDA 库），须同步更新 `THIRD_PARTY_LICENSES.txt` 与 `docs/THIRD_PARTY_LICENSES.md`
- 主包 Hatch wheel（`embodied-agent`/`embodied-simulator`）本身无原生组件，不涉及第三方随包分发；若未来用 PyInstaller 打包二进制，B 类 GPL/专有义务将触发（`docs/THIRD_PARTY_LICENSES.md` §4 已有预案）

## 追加：全量第三方依赖审计（2026-09-02 晚）

对照 `uv.lock`（115 包，dist-info 实测许可）与前端 node_modules 全量扫描：

- **Python 依赖**：非宽松项（piper-tts GPL-3.0、azure 专有、paramiko LGPL-2.1、pyinstaller GPLv2、pyinstaller-hooks-contrib GPLv2、bidict/certifi/pathspec MPL-2.0、tqdm MPL+MIT、scipy 捆绑 GPL/LGPL 运行时）全部已在文档 §1.1/§1.2/§4 覆盖；新增补充 **playwright**（webgl 直接依赖，Apache-2.0）与 **onnxruntime**（piper-tts 传递，MIT）两行
- **前端**：顶层 9 包全 MIT（版本与 package-lock 实测一致）；传递依赖全宽松（MIT/ISC/BSD/BlueOak/CC0/Apache-2.0），无 copyleft；§2 措辞由"全部为 MIT"修正为"全宽松"
- **vendor three.js 生态**：three r185（头部 Copyright 2010-2026 MIT）、three-gpu-pathtracer 0.0.24、three-mesh-bvh 0.9.14，版本/许可与文档 §3.3 一致，LICENSE 文件齐全
- **deploy/linux**：仅标准库 + 已列依赖（numpy/pydantic/fastapi/loguru），无新增第三方
- **版本核对**：§1.1 表 29 项版本号与 uv.lock 全一致，无过期

测试结果：文档-only 改动，无代码变更；审计结论已落 `docs/THIRD_PARTY_LICENSES.md` §5 第 5 条。
