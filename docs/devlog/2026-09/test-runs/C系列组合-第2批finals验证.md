[rig] 构建实机数据 chain rig（bj1 + runtime 重锚 + 实机 FOV + 真实标定回放）…
[rig] chain rig 就绪（33s）
[rig] 构建总决赛九块 rig（bj1-3 + 标定产物移植，场景 c7_learn_translate 专用）…
[rig] finals rig 就绪（14s）

═══ 场景 c7_learn_translate：组合对照：学习→纯平移 60mm→1+1（无档位切换无框角歧义的应该全对基线） ═══
[rig] 构建总决赛九块 rig（bj1-3 + 标定产物移植，场景 c5_dual_card_dual_twist 专用）…
ERROR:    Traceback (most recent call last):
  File "D:\code\Embodied-Intelligence\.agents\worktree\combos-20260927\.venv\Lib\site-packages\starlette\routing.py", line 645, in lifespan
    await receive()
  File "D:\code\Embodied-Intelligence\.agents\worktree\combos-20260927\.venv\Lib\site-packages\uvicorn\lifespan\on.py", line 137, in receive
    return await self.receive_queue.get()
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "D:\Python\Lib\asyncio\queues.py", line 186, in get
    await getter
asyncio.exceptions.CancelledError

[rig] finals rig 就绪（17s）

═══ 场景 c5_dual_card_dual_twist：组合：跨局状态链——学习→扭 63.56°→卡A→再扭 −90°→卡B（双对齐/双叠放/二次变换） ═══
[FAIL] c5_dual_card_dual_twist: AssertionError('对齐旋转 -153.54° ≠ 期望 -90.0°: 开局锚点对齐:平移 (-1085.2, +273.9)mm 旋转 -153.54°,inlier 6;建议跑一轮验证模式确认对齐后精度')

═══ 任务二验证汇总 ═══
[PASS] c7_learn_translate（35s）
       [log] agent/board_align_applied: 开局锚点对齐:平移 (+2.0, +61.6)mm 旋转 +0.27°,inlier 6;建议跑一轮验证模式确认对齐后精度
       [log] agent/search_start: 源区视觉搜索:青方块
       [log] agent/search_retry: 站位 source_area_obs 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 source_area_obs 未覆盖
       [log] agent/search_found: 站位 source_sub_1 找到青方块,记为源区首选观察位
       C7 平移 60mm：对齐跟随（0°）、2/2、对心 0.28mm
[FAIL] c5_dual_card_dual_twist（40s）
       C5 学习完成：6 样本
       [log] agent/board_align_applied: 开局锚点对齐:平移 (-44.7, +603.2)mm 旋转 +63.38°,inlier 6;建议跑一轮验证模式确认对齐后精度
       [log] agent/search_start: 源区视觉搜索:青方块
       [log] agent/search_retry: 站位 source_area_obs 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 source_area_obs 未覆盖
       [log] agent/search_found: 站位 source_sub_1 找到青方块,记为源区首选观察位
       错误首行: AssertionError('对齐旋转 -153.54° ≠ 期望 -90.0°: 开局锚点对齐:平移 (-1085.2, +273.9)mm 旋转 -153.54°,inlier 6;建议跑一轮验证模式确认对齐后精度')
共 2 场景：1 过 / 1 败；报告 data\task2_verify\20260927_023757\report.json
总耗时 140s；trace/证据在 data\task2_verify\20260927_023757\rig
