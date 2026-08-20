# GUI 前端构建产物 dist 入库（issue #631）

## 背景

现场反馈（issue #631 + 会话追问）：27 点标定完成点确认后前端停在"待台面帧"界面无下一步按钮，且 9 点标定页面残留已退役的"分层/标定层管理"选项卡。

排查结论：**非源码 bug，是前端构建产物陈旧**。#590（全局相机模型重写）8 月 20 日合入并删除了分层 UI、新增 `table_wait` 阶段（finish 求解后等操作员把标定块挪到源区台面，点"确认台面帧"发布），但本机 `frontend/dist/` 停留在 8 月 19 日构建——旧页面配新后端：旧界面无 `table_wait` 对应按钮（卡死、无下一步），分层 UI 也因此"残留"。

## 修改文件

- `.gitignore`：`src/embodied_agent/gui/frontend/dist/` 由忽略改为取反（`!`），解除上方 `dist/` 通配忽略，构建产物入库。
- `src/embodied_agent/gui/frontend/dist/`：`npm run build` 重建并首次入库（含 `table_wait` 确认台面帧流程，无分层残留，已 grep 验证）。
- `src/embodied_agent/gui/AGENTS.md`：构建/运行与注意事项小节同步"dist 已入库、重建后随前端变更同 PR 提交"规则。

## 变更点

- 前端产物入库后，任何机器拉取代码即得到与源码配套的页面，杜绝"合并后忘了 build → 旧界面配新后端"这类问题再次发生。
- 新流程约定：改 `frontend/src/` 的 PR 必须包含重建后的 `frontend/dist/`（gui/AGENTS.md 已写明）。

## 测试结果

- `npm test`（Vitest）：26/26 通过。
- `npm run build`：成功；产物 grep 验证——"确认台面帧/待台面帧"存在，"标定层管理/托盘底板层/槽内物块层"零残留。
- 后端无改动，未跑 Python 测试。

## 遗留问题 / 下一步

- 现场收尾：合并后硬刷新（Ctrl+F5）8080 页面；若 serve 未重启，`table_wait` 会话仍在内存，把标定块挪到源区台面点"确认台面帧"即可发布模型，无需重扫 27 点；若已重启则取消会话重标。
- 可选防再犯：serve 启动时比对 dist 与 src 的新旧并告警（未开 issue，成本收益待定）。
