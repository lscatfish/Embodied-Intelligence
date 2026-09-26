[rig] 构建实机数据 chain rig（bj1 + runtime 重锚 + 实机 FOV + 真实标定回放）…
[rig] chain rig 就绪（33s）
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

[rig] finals rig 就绪（14s）

═══ 场景 c5_dual_card_dual_twist：组合：跨局状态链——学习→扭 63.56°→卡A→再扭 −90°→卡B（双对齐/双叠放/二次变换） ═══
[FAIL] c5_dual_card_dual_twist: AssertionError('C5 卡B 未全成: {"time": "2026-09-27T02:42:56.739", "success": false, "status": "failed", "duration_s": 5.48, "card_total": 2, "completed": 0, "uncompleted": 2, "steps": [{"seq": 1, "status": "skipped", "source_kind": "block", "source_color": "粉", "target_kind": "tray", "target_color": "红", "reason": "block_not_found", "dependency_seq": null, "recovery": null, "geometry_fingerprint": "d485c07854498dff98f94d6f6798eaec645eca9ab13e576ed16b88eb0acc0bf6", "image_evidence": ["data\\\\task2_verify\\\\20260927_024130\\\\rig\\\\finals_c5_dual_card_dual_twist\\\\images\\\\00_202609270242528299.jpeg", "data\\\\task2_verify\\\\20260927_024130\\\\rig\\\\finals_c5_dual_card_dual_twist\\\\images\\\\00_202609270242523446.jpeg"]}, {"seq": 2, "status": "blocked", "source_kind": "block", "source_color": "棕", "target_kind": "block", "target_color": "粉", "reason": "承载方块未放置（第1步未完成）", "dependency_seq": 1, "recovery": null, "geometry_fingerprint": null, "image_evidence": []}]}')

═══ 任务二验证汇总 ═══
[FAIL] c5_dual_card_dual_twist（40s）
       C5 学习完成：6 样本
       [log] agent/board_align_applied: 开局锚点对齐:平移 (-49.1, +609.2)mm 旋转 +64.11°,inlier 6;建议跑一轮验证模式确认对齐后精度
       [log] agent/search_start: 源区视觉搜索:青方块
       [log] agent/search_retry: 站位 source_area_obs 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 source_area_obs 未覆盖
       [log] agent/search_found: 站位 source_sub_1 找到青方块,记为源区首选观察位
       错误首行: AssertionError('C5 卡B 未全成: {"time": "2026-09-27T02:42:56.739", "success": false, "status": "failed", "duration_s": 5.48, "card_total": 2, "completed": 0, "uncompleted": 2, "steps": [{"seq": 1, "status": "skipped", "source_kind": "block", "source_color": "粉", "target_kind": "tray", "target_color": "红", "reason": "block_not_found", "dependency_seq": null, "recovery": null, "geometry_fingerprint": "d485c07854498dff98f94d6f6798eaec645eca9ab13e576ed16b88eb0acc0bf6", "image_evidence": ["data\\\\task2_verify\\\\20260927_024130\\\\rig\\\\finals_c5_dual_card_dual_twist\\\\images\\\\00_202609270242528299.jpeg", "data\\\\task2_verify\\\\20260927_024130\\\\rig\\\\finals_c5_dual_card_dual_twist\\\\images\\\\00_202609270242523446.jpeg"]}, {"seq": 2, "status": "blocked", "source_kind": "block", "source_color": "棕", "target_kind": "block", "target_color": "粉", "reason": "承载方块未放置（第1步未完成）", "dependency_seq": 1, "recovery": null, "geometry_fingerprint": null, "image_evidence": []}]}')
共 1 场景：0 过 / 1 败；报告 data\task2_verify\20260927_024130\report.json
总耗时 87s；trace/证据在 data\task2_verify\20260927_024130\rig
