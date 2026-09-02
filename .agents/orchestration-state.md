# ready-for-agent issue 批量处理统筹状态（已全部完成）

> **最终状态（2026-09-02 夜～09-03 晨，会话收口）**：43/43 issue 全部处理完毕。
> - **42 个合并 PR**（#1246-#1254、#1255-#1266、#1267-#1274、#1276-#1289，含 #1287 评审补救），对应 42 个 issue 均已打 `completed`（保持 OPEN，合入 main 后可关）
> - **1 个误报关闭**：#1035（Python 3.13 wait_for 语义，close as not planned + wontfix）
> - 无开放 PR；本地 building 已快进至 0df75f83
> - 子代理另开跟踪票：#1282（flaky 视觉测试）
> - 残留未删目录（进程占用，用户处理）：`.agents/worktree/{1062-goto-motion-hub-gate, 1081-speech-panel-saved-location, 1087-on-save-zone-refresh, 1141-quadrant-label-mirror, issue1026-capture-timeout}`（git worktree 注册已全部清除，仅剩目录）
> - 评审报告存档：`.agents/reviews/`（pr1250/1253/1254/1260/1267/1281）
> - 各 PR 内遗留观察（后续小票候选）均已在 PR 正文/issue 评论落档

以下为过程记录（历史保留）：

## 在跑的子代理

（无——全部完成）

## 全局规则备忘

- 用户已授权：主控可管理员权限合并 PR（覆盖 AGENTS.local.md 的"不允许自主合并"）
- 子代理：general-purpose 最多并发 3，gg-glm 最多并发 1，一律后台
- general 掉线 → SendMessage 让它继续；连续 5 次派发 general 立刻失败 = 5 小时额度用完 → 等在跑的收尾 → 停止 + 写 handoff 到项目根目录
- review：大中改动派一个 general 双轴（Standards+Spec），简单可不 review；结果 SendMessage 发给写代码的子代理或 md 文件传递
- 跳过标准：业务流程有非既定决定性更改的 issue（需产品决策）→ 不改代码，开 issue/评论记录
- worktree 删除被占用 → 跳过不删（用户明天删）
- 合并后：给关联 issue 加 `completed` 标签（gh issue edit N --add-label completed）；PR 用 merge commit（--merge）
- CI 在 PR（building）上跑，合并前看 CI 绿
- **⚠️ CI 实际已临时关闭（用户 2026-09-02 确认，run 记录停在 09-01 08:58，workflow API 显示 active 但 PR 不触发）**：合并前门禁 = 在 PR 的 worktree 本地跑 ci.yml 等效流程：
  - python job（src/embodied_agent、robot_protocol、tests 对应）：`uv run ruff format --check src/embodied_agent/ src/robot_protocol/ tests/embodied_agent/ tests/robot_protocol/ tests/conftest.py` + `ruff check` 同范围 + `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`
  - sim job（src/simulator、tests/simulator）：`ruff format --check`/`ruff check` 于 src/simulator/ tests/simulator/ + `uv run pytest tests/simulator/ -n 4`
  - 勿为门禁重跑 uv sync（worktree 环境是 CI 超集）；已通知三个在跑子代理此修正

## 派发策略（用户指示，两次修正后的最终版）

- **复杂任务 → gg-glm**（串行，并发上限 1）；**简单任务 → general-purpose**（并发上限 3）
- **⚠️ 一个子代理只处理一个 issue，禁止复用**（用户 2026-09-02 夜明确纠正）：每个 issue 新开子代理（Agent 新派发）；SendMessage 仅用于掉线/停滞子代理的「继续当前任务」，不用于派新 issue
- 用户已授权主控管理员权限合并 PR（覆盖 AGENTS.local.md 的"不允许自主合并"）

## 派发策略过渡状态

R3 轮三个在跑子代理（#1037/#1047/#1139）是复用派发的——已在中途，让它们完成当前 issue 后不再续派；此后一律新开子代理。

## 车道与队列（同车道 issue 文件相近，串行处理避免自冲突；车道间文件不重叠）

- LANE-G1（general·简单·gui/api + logs）: #1064(在跑) → #1065 → #1066 → #1067 → #1068 → #1063
- LANE-G2（general·简单·net 收尾 + 杂项）: #1035(在跑) → #1037 → #1099 → #1095 → #1020 → #1039
- LANE-G3（general·简单·speech）: #1056(在跑) → #1139 → #1140 → #1058 → #1059
- LANE-GLM（glm·复杂·串行）: #1141(在跑·简单·勿回退) → #1047 → #1033 → #1046（须在 #1047 后，同文件）→ #1053 → #1045 → #1042 → #1074 → #1090 → #1062 → #1036（须在 #1035 合并后，同文件）→ #1055 → #1054 → #1091 → #1093 → #1027
- 待分配池（车道空闲时按文件不重叠、按难度分流取）: #1038 #1032 #1030（原子写类·简单）、#1041（homography）、#1137 #1142（测试类）、#1071（gui/ops）、#1087 #1081 #1076（frontend·简单）

## 在跑的子代理

| agentId | 类型 | 任务 | 状态 |
|---|---|---|---|
| agent_00ef49ad | glm | #1071 切换无回滚（**最后一个 issue**） | 完成（PR #1289 MERGED） |

## 剩余待派池（0）

全部 43 个 issue 已收口。

## 里程碑

42/43 收口（41 个功能 PR 合并 + #1287 评审补救 PR + #1035 误报关闭）。等 #1071 完成后收尾：合并→写总结报告。子代理另开跟踪票：#1282（flaky 视觉测试）

## 已合并 PR 汇总（截至本轮）

共 34 个：#1246-#1254 #1255-#1266 #1267-#1279（缺号无）对应 issue：1064 1141 1056 1066 1047 1139 1065 1037 1033 1099 1053 1045 1020 1068 1042 1095 1030 1090 1032 1038 1076 1046 1087 1067 1041 1081 1074 1039 1062 1027 1063 1137 1142 1036 + 误报关闭 #1035。**35/43 收口**

## 已合并 PR 汇总（截至本轮）

共 30 个：#1246 #1247 #1248 #1249 #1250 #1251 #1252 #1253 #1254 #1255 #1256 #1257 #1258 #1259 #1260 #1261 #1262 #1263 #1264 #1265 #1266 #1267 #1268 #1269 #1270 #1271 #1272 #1273 #1274 #1275（对应 issue：1064 1141 1056 1066 1047 1139 1065 1037 1033 1099 1053 1045 1020 1068 1042 1095 1030 1090 1032 1038 1076 1046 1087 1067 1041 1081 1074 1039 1062 1027）+ 误报关闭 #1035。**31/43 收口**
- **PR #1250**（#1047 迁移 journal 原子化 + 评审补充 23a46973）→ MERGED，评审 PASS-with-nits → P2-1/P2-2 已落实（发现评审一行修法不足，做双重归一化全对齐 30 万样本 0 失配），已打标清树，#331 方案评论已回写。**#1046 已解锁**。P2-3/P3 留后续
- **PR #1260**（#1042 cross5/grid2x2 start 拒绝 + 评审修正 f5a411f0）→ MERGED，评审 PASS-with-nits → P1 工程阈值口径修正+P2 引导文案/plane 用例已落实（门禁 1733 passed），已打标清树。**#1041 已解锁**
- **PR #1253**（#1037 open() 取消三分修复）→ MERGED 0acf7f51，评审 PASS（2 条 P2 已落档 issue 评论），已打标清树
- **PR #1254**（#1033 补偿会话五点修复 + 评审补充 b4258820）→ MERGED，评审 PASS-with-nits 后补 P2 变红测试 + P3 testkit 收敛（agent_8183383f，门禁 1737 passed），已打标清树
- agent_8183383f → 补测试任务完成 | general | — | 退役 |
- **PR #1255**（#1099 vision 存图 to_thread）→ MERGED cb30a4ff，sim+python 双门禁绿（527+1731），主控自查通过，已打标清树
- **PR #1256**（#1053 plane/sweep 守卫移锁内）→ MERGED 53b00829，主控自查通过（机械守卫移动+红绿验证，门禁 1733 passed），已打标清树
- **PR #1257**（#1020 cli 关停 zip 失配，语义判定 eai_box 不入清单+shutdown_items 单一来源）→ MERGED ef11a039，主控自查通过，已打标清树
- **PR #1258**（#1045 placement 取消 TOCTOU，判定移锁内）→ MERGED ac8be369，主控自查通过（同 #1256 范式+红绿验证，门禁 1732 passed），已打标清树。遗留：start 外层 except 锁外 _safe_cancel 双跑为旧实现同位同构，如需收口另开子票（PR 备注已记）
- **PR #1259**（#1068 tail=0 边界，`if n<=0: return []`）→ MERGED 31334b49，门禁 1732 passed，已打标清树。遗留：read_before 的 limit<=0 另成边界，不在本票范围
- **PR #1261**（#1095 Edge 误分类，精确信号）→ MERGED 1880c2d5，sim 门禁 528 passed，已打标清树
- **PR #1262**（#1030 waypoint 原子写收敛+展示顺序锁定）→ MERGED ccaa2eb6，门禁 1737 passed，已打标清树
- **PR #1263**（#1090 yaw 变换五处收敛 coords.py，20000 采样严格相等验证，否决票面错误建议④）→ MERGED 7b1d8941，sim 门禁 526 passed，已打标清树
- **PR #1264**（#1032 motion 配置原子写收敛 write_json_verified）→ MERGED c4788adb，门禁 1735 passed，已打标清树。遗留观察：vision/service.py::_publish_preview 与 runtime_config.py::_prepare_initial_root 为不同原语不入本票（PR 已记）
- **PR #1265**（#1038 finalize 原子写+移出事件循环）→ MERGED 80bfff12，门禁 1782 passed，已打标清树
- **PR #1266**（#1076 前端 409 重试失败反馈）→ MERGED dbcffa07，npm 83 用例+build 绿，已打标清树
- **PR #1268**（#1087 前端站位刷新）→ MERGED 82fc0348，与 #1266 的 dist 冲突由主控手动解决（合并 building+npm 重建 dist，85 用例绿），已打标；worktree 目录被占用未删（留用户）
- **PR #1269**（#1067 删除 /eai_box/status legacy 兼容分支+旧测试迁移，失败链证伪+消费方排查）→ MERGED ba0f76d7，门禁 1781 passed，已打标清树
- **PR #1270**（#1041 scanner 游标契约，删无条件写点+修正矛盾旧测试）→ MERGED 5e22ce18，门禁 1789 passed，已打标清树
- **PR #1271**（#1081 前端语音面板 saved 口径三处修正）→ MERGED cf5a7372，dist 冲突主控解决（npm 重建），已打标；worktree 目录被占未删
- **PR #1272**（#1074 部署器基类收敛+244/−271，调用方零改动）→ MERGED bb0a1ca9，门禁 1781 passed，已打标清树。遗留：remote_deploy.py 第三处实现收编与 #1072 sudo 修复（PR 外注明）
- **PR #1267**（#1046 迁移一次性·代际机制 + 评审补充 388863e6）→ MERGED，评审 PASS + P2 已落实（journal schema 校验+恢复断言+docstring+旧格式拒绝测试，门禁 1783 passed），已打标清树
- **PR #1273**（#1039 相机存档畸形：IndexError/AttributeError 逃逸修复+单边 null 误诊不改；5 回归）→ MERGED d262ca9f，门禁 1785 passed，已打标清树

## 已合并 PR

- **PR #1246**（#1064 路径穿越）→ MERGED d0434f02，门禁 1736 passed，已打标清树
- **PR #1248**（#1056 语音阻塞IO）→ MERGED abc01830，门禁 1733 passed，已打标清树
- **PR #1249**（#1066 后台任务吞异常）→ MERGED 36be19ad，门禁 1733 passed，已打标清树
- **PR #1247**（#1141 象限标签）→ MERGED 9fbc3389，sim 门禁 526 passed + 1 个 GPU 偶发（test_pt_renderer_contract 并行抢 GPU 失败，单独重跑 82s 通过）；已打标；worktree 1141 目录被占用未删（留给用户）
- **PR #1251**（#1139 kws skipif 连坐）→ MERGED，门禁 1736 passed，已打标清树
- **PR #1252**（#1065 read_before 阻塞）→ MERGED，门禁 1731 passed（to_thread 包装两行改动），已打标清树

## 已关闭误报

- **#1035**（探活 TOCTOU）：Python 3.13 wait_for 同步入协程，快照→取锁无挂起点，窗口不存在；已评论落档 + close as not planned + wontfix。附带记录了被否决的语义加固选项（CommandQueueTimeoutError 等）

## 经验教训

- 门禁命令勿用管道 tail（exit code 被 tail 吞，会掩盖测试失败）——直接跑看末尾输出
- GPU 测试与其他门禁并行跑会偶发失败，失败时单独重跑定位真伪

## 已关闭误报

- **#1035**（探活 TOCTOU）：Python 3.13 wait_for 同步入协程，快照→取锁无挂起点，窗口不存在；已评论落档 + close as not planned + wontfix。附带记录了被否决的语义加固选项（CommandQueueTimeoutError 等）

## 队列备忘（现行）

- LANE-G1: #1066(在跑) → #1065 → #1067 → #1068 → #1063
- LANE-G2: #1037(在跑) → #1099 → #1095 → #1020 → #1039
- LANE-G3: #1139(在跑) → #1140 → #1058 → #1059
- LANE-GLM: #1047(在跑) → #1033 → #1046（须在 #1047 后）→ #1053 → #1045 → #1042 → #1074 → #1090 → #1062 → #1036 → #1055 → #1054 → #1091 → #1093 → #1027
- 待分配池: #1038 #1032 #1030（原子写·简单）、#1041、#1137 #1142（测试类）、#1071、#1087 #1081 #1076（frontend）

## 跳过/需用户决策

（暂无）
