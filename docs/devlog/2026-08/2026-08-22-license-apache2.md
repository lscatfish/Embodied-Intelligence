# 2026-08-22 开源协议切换：AGPL-3.0 → Apache-2.0（issue #564 / PR #723）

## 修改文件

- `LICENSE`：AGPL-3.0 全文替换为 Apache License 2.0（PR #723 首提交）
- `pyproject.toml`：补 `license = "Apache-2.0"` 元数据字段（PEP 639，此前缺失导致包元数据与 LICENSE 不一致）
- `README.md`：新增 License 章节，声明 Apache-2.0 并指向 LICENSE 与第三方许可文档
- `docs/THIRD_PARTY_LICENSES.md`：新建第三方许可清单（依赖/模型/素材许可表、分发边界、copyleft 合规说明、需人工复核清单）
- `AGENTS.md`：根目录速查表 docs/ 行补充 THIRD_PARTY_LICENSES.md 条目

## 功能点

- 协议从强 copyleft（AGPL-3.0，且原文件为模板直放、无版权行）切换为 Apache-2.0：商业友好、带专利授权、与 sherpa-onnx/opencv/mujoco 等大头依赖同许可
- 依赖许可证全量扫描（uv.lock 110 包 + 前端）：发现两个高风险管理项——piper-tts 1.5.0（PyPI OHF-voice 发布，GPL-3.0-or-later，上游 rhasspy/piper 为 MIT 需人工复核）、azure-cognitiveservices-speech（微软专有 SDK）；其余 copyleft（pyinstaller GPL+例外、paramiko LGPL、MPL 系）为低风险附声明即可

## 测试结果

- 未改业务代码，不涉及测试
- 依赖扫描数据来源：PyPI JSON 元数据（uv.lock 版本为准）

## 核实补充（2026-08-22 第二轮）

- 预研报告"需人工复核"8 项全部在线核实完毕：piper 语音模型 MIT（HF 页面）、silero VAD MIT、fsspec BSD-3、mypy-extensions MIT、azure-core MIT、pyinstaller-hooks-contrib 双许可（hooks GPL-2.0-or-later / runtime hooks Apache-2.0）、piper-tts PyPI 版 GPL-3.0 属实（OHF-voice/piper1-gpl）、azure-cognitiveservices-speech 专有属实（PyPI 分类器）
- 分发边界澄清为三类：A 仓库内（Apache-2.0 覆盖）/ B 安装期依赖（仅打包分发时附声明）/ C 模型文件（gitignore 不入库，内部部署使用，无再分发义务）
- 确认本项目只使用 azure SDK 代码、未纳入任何 Azure 模型资产
- `docs/THIRD_PARTY_LICENSES.md` 重写为三类边界结构，"需人工复核"缩减为两项真需拍板项（分发包形式、版权归属行）

## 闭环（2026-08-22 第三轮）

- 用户确认：**纯源码开源（GitHub 仓库），不打包发布独立二进制** → B 类安装期依赖（piper-tts GPL / azure 专有）均不触发再分发义务，合规负担清零
- 新建 `NOTICE`：版权声明 `Copyright 2026 The Embodied-Intelligence Contributors` + 关键第三方组件清单（指向 THIRD_PARTY_LICENSES.md）
- `README.md` License 章节补版权行与 NOTICE 指向
- `docs/THIRD_PARTY_LICENSES.md` 第 4/5 节更新：B 类义务消除、两项悬项闭环（分发包形式=不打包、版权归属=已落 NOTICE）
- 开源准备完成态：LICENSE（Apache-2.0 全文）+ NOTICE + README 声明 + pyproject 元数据 + 第三方许可清单，仓库设为 Public 即可

## 遗留问题 / 下一步

- 无遗留悬项；若未来改变分发形式（打包发布/分发模型文件），须回到 THIRD_PARTY_LICENSES.md 第 4 节逐项复核
