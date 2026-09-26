[rig] 构建实机数据 chain rig（bj1 + runtime 重锚 + 实机 FOV + 真实标定回放）…
[rig] chain rig 就绪（33s）
[rig] 构建总决赛九块 rig（bj1-3 + 标定产物移植，场景 c6_learn_twist_hidden_slot 专用）…
[rig] finals rig 就绪（14s）

═══ 场景 c6_learn_twist_hidden_slot：组合最严：学习→63.56°+一槽主位不可见→六块 ±45° 全链（对齐 5 锚+隐藏槽+补偿跨档位） ═══
[rig] 构建总决赛九块 rig（bj1-3 + 标定产物移植，场景 c8_learn_midsession_twist 专用）…
[rig] finals rig 就绪（14s）

═══ 场景 c8_learn_midsession_twist：组合：2 轮学习轮间板拧 45°（守卫重建，单测只锁过 10°）→学后再拧 −63.56°→1+1 ═══
[FAIL] c8_learn_midsession_twist: AssertionError("C8 学习样本异常: [(1, 'ok'), (1, 'ok'), (1, 'ok'), (1, 'ok'), (1, 'ok'), (1, 'failed'), (2, 'ok'), (2, 'ok'), (2, 'ok'), (2, 'ok'), (2, 'ok'), (2, 'ok')]")
[rig] 构建总决赛九块 rig（bj1-3 + 标定产物移植，场景 c9_residual_mixed_anchor 专用）…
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

═══ 场景 c9_residual_mixed_anchor：组合：学习→残块 2 槽占观测+63.56° 扭转→1+1（混合锚点 4 对框角+残块随动） ═══
[FAIL] c9_residual_mixed_anchor: AssertionError('C9 未全成: {"time": "2026-09-27T03:01:39.476", "success": false, "status": "failed", "duration_s": 1.88, "card_total": 2, "completed": 0, "uncompleted": 2, "steps": [{"seq": 1, "status": "skipped", "source_kind": "block", "source_color": "青", "target_kind": "tray", "target_color": "红", "reason": "tray_pose_uncertain", "dependency_seq": null, "recovery": null, "geometry_fingerprint": "5b2b0d0dbc2ee291c4144036703af888db2e923fe3661bcb80e738c0c3c5db0f", "image_evidence": ["data\\\\task2_verify\\\\20260927_025822\\\\rig\\\\finals_c9_residual_mixed_anchor\\\\images\\\\00_202609270301388117.jpeg"]}, {"seq": 2, "status": "blocked", "source_kind": "block", "source_color": "棕", "target_kind": "block", "target_color": "青", "reason": "承载方块未放置（第1步未完成）", "dependency_seq": 1, "recovery": null, "geometry_fingerprint": null, "image_evidence": []}]}')

═══ 任务二验证汇总 ═══
[PASS] c6_learn_twist_hidden_slot（52s）
       C6 学习完成：6 样本
       C6 完成 6/6：['橙', '紫', '红', '绿', '蓝', '黄']
       [log] agent/board_align_applied: 开局锚点对齐:平移 (-105.2, +605.6)mm 旋转 +63.66°,inlier 5;建议跑一轮验证模式确认对齐后精度
       [log] agent/search_start: 目标区视觉搜索:红槽
       [log] agent/search_found: 站位 target_sub_1 找到红槽,记为目标区首选观察位
       [log] agent/board_follow_trust_observed: 红 无建图先验,全板变换在案,唯一所见候选采信为该槽
       [log] agent/search_start: 源区视觉搜索:橙方块
       [log] agent/search_found: 站位 source_area_obs 找到橙方块,记为源区首选观察位
[FAIL] c8_learn_midsession_twist（45s）
       错误首行: AssertionError("C8 学习样本异常: [(1, 'ok'), (1, 'ok'), (1, 'ok'), (1, 'ok'), (1, 'ok'), (1, 'failed'), (2, 'ok'), (2, 'ok'), (2, 'ok'), (2, 'ok'), (2, 'ok'), (2, 'ok')]")
[FAIL] c9_residual_mixed_anchor（24s）
       错误首行: AssertionError('C9 未全成: {"time": "2026-09-27T03:01:39.476", "success": false, "status": "failed", "duration_s": 1.88, "card_total": 2, "completed": 0, "uncompleted": 2, "steps": [{"seq": 1, "status": "skipped", "source_kind": "block", "source_color": "青", "target_kind": "tray", "target_color": "红", "reason": "tray_pose_uncertain", "dependency_seq": null, "recovery": null, "geometry_fingerprint": "5b2b0d0dbc2ee291c4144036703af888db2e923fe3661bcb80e738c0c3c5db0f", "image_evidence": ["data\\\\task2_verify\\\\20260927_025822\\\\rig\\\\finals_c9_residual_mixed_anchor\\\\images\\\\00_202609270301388117.jpeg"]}, {"seq": 2, "status": "blocked", "source_kind": "block", "source_color": "棕", "target_kind": "block", "target_color": "青", "reason": "承载方块未放置（第1步未完成）", "dependency_seq": 1, "recovery": null, "geometry_fingerprint": null, "image_evidence": []}]}')
共 3 场景：1 过 / 2 败；报告 data\task2_verify\20260927_025822\report.json
总耗时 198s；trace/证据在 data\task2_verify\20260927_025822\rig
