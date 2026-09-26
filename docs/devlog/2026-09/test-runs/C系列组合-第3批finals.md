[rig] 构建实机数据 chain rig（bj1 + runtime 重锚 + 实机 FOV + 真实标定回放）…
[rig] chain rig 就绪（34s）
[rig] 构建总决赛九块 rig（bj1-3 + 标定产物移植，场景 c5_dual_card_dual_twist 专用）…
[rig] finals rig 就绪（14s）

═══ 场景 c5_dual_card_dual_twist：组合：跨局状态链——学习→扭 63.56°→卡A→再扭 −90°→卡B（双对齐/双叠放/二次变换） ═══
[rig] 构建总决赛九块 rig（bj1-3 + 标定产物移植，场景 c6_learn_twist_hidden_slot 专用）…
[rig] finals rig 就绪（14s）

═══ 场景 c6_learn_twist_hidden_slot：组合最严：学习→63.56°+一槽主位不可见→六块 ±45° 全链（对齐 5 锚+隐藏槽+补偿跨档位） ═══
[FAIL] c6_learn_twist_hidden_slot: KeyError('source')
[rig] 构建总决赛九块 rig（bj1-3 + 标定产物移植，场景 c10a_midgame_twist_last_slot_visible 专用）…
[rig] finals rig 就绪（14s）

═══ 场景 c10a_midgame_twist_last_slot_visible：组合：五块入槽后中盘拧 63.56°、空槽可见（全板观测 5 槽块顶替仅 1 对框角） ═══
[rig] 构建总决赛九块 rig（bj1-3 + 标定产物移植，场景 c10b_midgame_twist_last_slot_hidden 专用）…
ERROR:    Traceback (most recent call last):
  File "D:\code\Embodied-Intelligence\.agents\worktree\combos-20260927\.venv\Lib\site-packages\starlette\routing.py", line 645, in lifespan
    await receive()
  File "D:\code\Embodied-Intelligence\.agents\worktree\combos-20260927\.venv\Lib\site-packages\uvicorn\lifespan\on.py", line 137, in receive
    return await self.receive_queue.get()
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "D:\Python\Lib\asyncio\queues.py", line 186, in get
    await getter
asyncio.exceptions.CancelledError

[rig] finals rig 就绪（14s）

═══ 场景 c10b_midgame_twist_last_slot_hidden：组合：五块入槽后中盘拧 63.56°+空槽出主位（双侧框角对为空——锁平移风险档） ═══

═══ 任务二验证汇总 ═══
[PASS] c5_dual_card_dual_twist（46s）
       C5 学习完成：6 样本
       [log] agent/board_align_applied: 开局锚点对齐:平移 (-45.9, +604.9)mm 旋转 +63.59°,inlier 6;建议跑一轮验证模式确认对齐后精度
       [log] agent/search_start: 源区视觉搜索:青方块
       [log] agent/search_retry: 站位 source_area_obs 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 source_area_obs 未覆盖
       [log] agent/search_found: 站位 source_sub_1 找到青方块,记为源区首选观察位
       [log] agent/board_align_applied: 开局锚点对齐:平移 (-1085.2, +273.9)mm 旋转 -153.54°,inlier 6;建议跑一轮验证模式确认对齐后精度
       [log] agent/search_start: 源区视觉搜索:青方块
       [log] agent/search_retry: 站位 source_area_obs 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 source_area_obs 未覆盖
       [log] agent/search_found: 站位 source_sub_1 找到青方块,记为源区首选观察位
       [log] agent/search_start: 源区视觉搜索:棕方块
       [log] agent/search_found: 站位 source_area_obs 找到棕方块,记为源区首选观察位
       C5 双卡双扭转：对齐 63.56°/−90° 均跟随，4/4，对心 0.81/0.45mm
[FAIL] c6_learn_twist_hidden_slot（51s）
       C6 学习完成：6 样本
       错误首行: KeyError('source')
[PASS] c10a_midgame_twist_last_slot_visible（46s）
       C10a 完成 5/6：['橙', '红', '绿', '蓝', '黄']
       [log] agent/search_start: 源区视觉搜索:橙方块
       [log] agent/search_found: 站位 source_area_obs 找到橙方块,记为源区首选观察位
       [log] agent/board_follow_abort: 板位姿不可重建(触发 ambiguity,检出 4 槽)——特征不足或几何矛盾,中止该步
[PASS] c10b_midgame_twist_last_slot_hidden（46s）
       C10b 契约：主位隐藏槽 ['red']（wide 全见）
       C10b 完成 5/6：['橙', '红', '绿', '蓝', '黄']
       [log] agent/search_start: 源区视觉搜索:橙方块
       [log] agent/search_found: 站位 source_area_obs 找到橙方块,记为源区首选观察位
       [log] agent/board_follow_abort: 板位姿不可重建(触发 ambiguity,检出 6 槽)——特征不足或几何矛盾,中止该步
共 4 场景：3 过 / 1 败；报告 data\task2_verify\20260927_024430\report.json
总耗时 281s；trace/证据在 data\task2_verify\20260927_024430\rig
