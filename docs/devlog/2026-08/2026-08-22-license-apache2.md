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

## 遗留问题 / 下一步

- 需人工复核清单（见 THIRD_PARTY_LICENSES.md 第 5 节）：piper-tts GPL 口径、azure EULA、piper 语音模型/silero/Azure 唤醒表许可、pyinstaller-hooks-contrib、azure-core/fsspec/mypy-extensions
- 复核完成后更新文档去悬项；比赛分发包（PyInstaller 产物）交付前随附第三方声明
