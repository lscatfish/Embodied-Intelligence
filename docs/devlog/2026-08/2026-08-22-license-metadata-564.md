# 开源协议元数据补齐（#564 后续）

## 修改文件

- `LICENSE`：附录（APPENDIX）版权行由占位符 `Copyright [yyyy] [name of copyright owner]` 填入 `Copyright 2026 The Embodied-Intelligence Contributors`，与 NOTICE、README 一致
- `src/embodied_agent/gui/frontend/package.json`：补充 `"license": "Apache-2.0"` 字段
- `pyproject.toml`：补充 `authors = [{ name = "The Embodied-Intelligence Contributors" }]`

## 功能点

- Apache-2.0 应用指引填写完整，仓库内版权归属表述三处（LICENSE 附录 / NOTICE / README）统一
- Python 与前端包元数据均声明许可与作者，与开源状态一致

## 检查结果

- 纯文档/元数据改动，无代码逻辑变更，未运行测试
- `uv.lock`、依赖无变化

## 遗留问题

- 源码文件头未添加 SPDX 许可声明（Apache-2.0 推荐但非强制，文件量大），已开 issue 跟踪，留待后续批量处理
