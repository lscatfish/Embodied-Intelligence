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
