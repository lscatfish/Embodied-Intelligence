[rig] 构建实机数据 chain rig（bj1 + runtime 重锚 + 实机 FOV + 真实标定回放）…
[xcheck] 红: VirtualCamera投影 (1530,2344) vs 渲染实测 无
[xcheck] 黄: VirtualCamera投影 (1569,1636) vs 渲染实测 (1568, 1635)
[xcheck] 蓝: VirtualCamera投影 (1608,930) vs 渲染实测 (1607, 929)
[xcheck] 橙: VirtualCamera投影 (909,2303) vs 渲染实测 无
[xcheck] 绿: VirtualCamera投影 (949,1598) vs 渲染实测 (953, 1601)
[xcheck] 紫: VirtualCamera投影 (989,896) vs 渲染实测 (989, 895)
[xcheck] 红: VirtualCamera投影 (1686,1782) vs 渲染实测 (1685, 1782)
[xcheck] 黄: VirtualCamera投影 (1840,1091) vs 渲染实测 (1839, 1090)
[xcheck] 蓝: VirtualCamera投影 (1994,402) vs 渲染实测 (1993, 400)
[xcheck] 橙: VirtualCamera投影 (1079,1643) vs 渲染实测 (1077, 1642)
[xcheck] 绿: VirtualCamera投影 (1233,956) vs 渲染实测 (1234, 956)
[xcheck] 紫: VirtualCamera投影 (1386,270) vs 渲染实测 (1385, 268)
[rig] chain rig 就绪（41s）

═══ 场景 s0_baseline：基线：真实挂载点位六块全成 + 检测/放置三自由度 ═══

═══ 场景 cal_bootstrap：标定分析：两代重标收敛（首代对心+自检修 e）——第二代对心锚点残偏 ═══

═══ 场景 cal_push_learn_selfcheck：标定分析：推压学习吸收（贴偏+自检开）——实机推荐工作流全链 ═══
    步1 红→黄: {'seq': 1, 'src': '红', 'tgt': '黄', 'status': 'completed', 'err_mm': 0.658, 'learned': True, 'push_correction_mm': 0.658}
    步2 绿→红: {'seq': 2, 'src': '绿', 'tgt': '红', 'status': 'completed', 'err_mm': 0.03, 'learned': True, 'push_correction_mm': 0.643}
    步3 橙→蓝: {'seq': 3, 'src': '橙', 'tgt': '蓝', 'status': 'completed', 'err_mm': 0.038, 'learned': True, 'push_correction_mm': 0.662}
    步4 蓝→紫: {'seq': 4, 'src': '蓝', 'tgt': '紫', 'status': 'completed', 'err_mm': 0.087, 'learned': True, 'push_correction_mm': 0.671}
    步5 黄→橙: {'seq': 5, 'src': '黄', 'tgt': '橙', 'status': 'completed', 'err_mm': 0.103, 'learned': True, 'push_correction_mm': 0.716}
    步6 紫→绿: {'seq': 6, 'src': '紫', 'tgt': '绿', 'status': 'completed', 'err_mm': 0.145, 'learned': True, 'push_correction_mm': 0.762}

═══ 场景 cal_skip_selfcheck：标定分析：R2 贴偏 + 跳自检——e×旋转暴露 ═══

═══ 场景 tray_drift_80mm：板漂移验证：步间板 +80mm ═══

═══ 场景 drift_red_30mm：板漂移找红槽：+30mm（双候选，hint 择近） ═══

═══ 场景 drift_red_300mm：板漂移找红槽：+300mm（全出视野） ═══

═══ 场景 s5_disambig：同色消歧：hint 择真 + AMBIGUITY 裁决 ═══

═══ 场景 s6_small_angle：小角度角落槽复检：wide 子站位深查（#1905） ═══

═══ 场景 rot_initial_plus90：鲁棒性：裁判初始摆盘 +90°（槽行列互换极端角） ═══

═══ 场景 arch_block_broken：鲁棒性：源区蓝块档案贴边失配——回退参与+诚实失败（2026-09-27 事故族；粗拍毒窗可命中邻色，抓放失败按诚实集合接纳） ═══
[trace] ARCH-BLOCK 未完成步（诚实）: [(4, 'failed', 'placement_failed'), (5, 'skipped', 'block_not_found')]

═══ 场景 arch_tray_broken：鲁棒性：目标区绿槽档案贴边失配——站位搜索后诚实跳过、5/6 完成 ═══

═══ 场景 s1a_rot_before_mapping：托盘建图前 45°：槽角检出 + 放置对正 ═══

═══ 场景 r2_source_partial：鲁棒性：源区拍不全（红/绿出主位，子站位可见）+ 步间裁判搬块换位换角 ═══
[FAIL] r2_source_partial: AssertionError('红 未入槽（on_table，块位 (-126.2,-131.9)mm）')
[rig] 构建总决赛九块 rig（bj1-3 + 标定产物移植，场景 f1_finals_single_stack 专用）…
[rig] finals rig 就绪（8s）

═══ 场景 f1_finals_single_stack：总决赛九块单叠放 1+1：orchestrator 全链 ═══
[rig] 构建总决赛九块 rig（bj1-3 + 标定产物移植，场景 split_mirror_7blocks 专用）…
[rig] finals rig 就绪（8s）

═══ 场景 split_mirror_7blocks：镜像分裂七块：红槽进主位组、两槽 wide-only、红块源区子位-only；红→wide 槽起步六槽排满 + 青叠红块（orchestrator 全链，无探针） ═══
[rig] 构建总决赛九块 rig（bj1-3 + 标定产物移植，场景 split_hazard_red_a 专用）…
[rig] finals rig 就绪（8s）

═══ 场景 split_hazard_red_a：4+2 家族 A 板（红绿挂载位-only）：红块先入主位蓝槽→找红槽（主位先看+排除+搜索）；版本一 7 步满额版 ═══
[rig] 构建总决赛九块 rig（bj1-3 + 标定产物移植，场景 split_cross_red_green_a 专用）…
[rig] finals rig 就绪（8s）

═══ 场景 split_cross_red_green_a：4+2 家族 A 板交叉：红块入挂载位橙槽→找红槽（双挂载位同框同色排除） ═══
[rig] 构建总决赛九块 rig（bj1-3 + 标定产物移植，场景 split_hazard_purple_profiled_b 专用）…
ERROR:    Traceback (most recent call last):
  File "D:\code\Embodied-Intelligence\.venv\Lib\site-packages\starlette\routing.py", line 645, in lifespan
    await receive()
  File "D:\code\Embodied-Intelligence\.venv\Lib\site-packages\uvicorn\lifespan\on.py", line 137, in receive
    return await self.receive_queue.get()
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "D:\Python\Lib\asyncio\queues.py", line 186, in get
    await getter
asyncio.exceptions.CancelledError

[rig] finals rig 就绪（7s）

═══ 场景 split_hazard_purple_profiled_b：purple_b + 近距紫档案注入（模拟归中位档案采齐）——验证失败根因=档案覆盖 ═══

═══ 任务二验证汇总 ═══
[PASS] s0_baseline（46s）
       S0: 完成 6/6，落点误差均值 0.071mm / 最大 0.118mm
[PASS] cal_bootstrap（39s）
       第一代（手贴 1.28mm 档 + 自检开）：贴偏实测 (-4.59,-0.26)mm，solved_e=[0.265, 0.298]，world_offset=[0.0, 0.0]
       第二代（重标对心 #1942 生产路径）：粗贴 (-1.93,+0.71)mm → 对心后锚点残偏 (+0.93,-0.27)mm（|e|=0.97），自检复核 solved_e=[0.874, 0.22]，reproj=0.1px
       传递系数 |e2|/|e1| = 0.21（第一代误差显著传给第二代对心）
[PASS] cal_push_learn_selfcheck（58s）
       六步逐步误差 [0.658, 0.03, 0.038, 0.087, 0.103, 0.145]；末步推压修正量 0.762mm
       前两步均值 0.34mm → 末两步均值 0.12mm，修正量收敛 0.762mm ≈ 底噪 0.65（吸收）
[PASS] cal_skip_selfcheck（53s）
       标定：贴偏实测 (-4.65,-0.28)mm，自检 跳过，world_offset=[0.0, 0.0]，reproj=0.1px
       cal_skip_selfcheck: 完成 6/6，落点误差均值 3.555mm / 最大 3.695mm
       e×旋转预测（δ=45°）3.57mm vs 实测均值 3.555mm——跳过自检的快速会话如实继承贴块误差（业务问题暴露）
[PASS] tray_drift_80mm（37s）
       [log] robot/obs_skip: 已在观察位 target_area_obs，跳过 goto
       [log] agent/task_optical_centering: 找槽: 粗拍 (424.1,295.6)mm → 归中移位 (+0.1,+37.6)mm → 精拍 (424.1,295.6)mm
       [log] agent/search_start: 源区视觉搜索:红方块
       [log] agent/search_found: 站位 source_area_obs 找到红方块,记为源区首选观察位
       [log] agent/task_optical_centering: 表面找块: 粗拍 (364.2,-32.3)mm → 归中移位 (-59.8,+60.3)mm → 精拍 (364.2,-32.2)mm
       [log] agent/task_optical_centering: 表面复检: 粗拍 (424.6,295.6)mm → 归中移位 (+0.6,+38.1)mm → 精拍 (424.6,295.6)mm
       [log] agent/search_start: 目标区视觉搜索:蓝槽
       [log] agent/search_exhausted: 目标区站位遍历完仍缺蓝槽
       [log] agent/task_optical_centering: 找槽: 粗拍 (419.1,220.7)mm → 归中移位 (-5.0,-37.3)mm → 精拍 (419.1,220.6)mm
       [log] agent/task_optical_centering: 表面找块: 粗拍 (424.2,-152.1)mm → 归中移位 (+0.2,-59.5)mm → 精拍 (424.2,-152.2)mm
       [log] agent/task_optical_centering: 表面复检: 粗拍 (419.6,220.6)mm → 归中移位 (-4.4,-36.9)mm → 精拍 (419.6,220.5)mm
       [log] agent/task_optical_centering: 找槽: 粗拍 (504.3,220.6)mm → 归中移位 (+80.2,-37.4)mm → 精拍 (504.1,220.6)mm
       [log] agent/task_optical_centering: 表面找块: 粗拍 (364.3,-152.0)mm → 归中移位 (-59.8,-59.4)mm → 精拍 (364.3,-152.2)mm
       [log] agent/task_optical_centering: 表面复检: 粗拍 (504.5,220.5)mm → 归中移位 (+80.5,-37.0)mm → 精拍 (504.4,220.5)mm
       [log] agent/search_start: 目标区视觉搜索:橙槽
       [log] agent/search_observation_conflict: T_RED 跨帧观测冲突(站位 target_sub_1,偏差 116.6mm),取最新帧
       [log] agent/search_exhausted: 目标区站位遍历完仍缺橙槽
       [log] agent/search_start: 目标区视觉搜索:紫槽
       [log] agent/search_observation_conflict: T_RED 跨帧观测冲突(站位 target_sub_1,偏差 116.6mm),取最新帧
       [log] agent/search_exhausted: 目标区站位遍历完仍缺紫槽
       tray_drift_80mm: 板平移 (+0.080,+0.000)m，第2步橙→蓝 = skipped（tray_not_found），总完成 3/6
       tray_drift_80mm: 完成 3/6，落点误差均值 0.401mm / 最大 0.462mm
[PASS] drift_red_30mm（40s）
       [log] robot/obs_skip: 已在观察位 target_area_obs，跳过 goto
       [log] agent/search_start: 源区视觉搜索:红方块
       [log] agent/search_found: 站位 source_area_obs 找到红方块,记为源区首选观察位
       [log] agent/search_start: 源区视觉搜索:橙方块
       [log] agent/search_found: 站位 source_area_obs 找到橙方块,记为源区首选观察位
       drift_red_30mm: 完成 6/6，落点误差均值 0.45mm / 最大 0.552mm
[PASS] drift_red_300mm（81s）
       [log] robot/obs_skip: 已在观察位 target_area_obs，跳过 goto
       [log] agent/search_start: 源区视觉搜索:红方块
       [log] agent/search_found: 站位 source_area_obs 找到红方块,记为源区首选观察位
       [log] agent/search_start: 目标区视觉搜索:红槽
       [log] agent/search_retry: 站位 target_area_obs 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 target_area_obs 未覆盖
       [log] agent/search_retry: 站位 target_sub_1 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 target_sub_1 未覆盖
       [log] agent/search_exhausted: 目标区站位遍历完仍缺红槽
       [log] agent/search_start: 目标区视觉搜索:蓝槽
       [log] agent/search_retry: 站位 target_area_obs 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 target_area_obs 未覆盖
       [log] agent/search_retry: 站位 target_sub_1 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 target_sub_1 未覆盖
       [log] agent/search_exhausted: 目标区站位遍历完仍缺蓝槽
       [log] agent/search_start: 目标区视觉搜索:紫槽
       [log] agent/search_retry: 站位 target_area_obs 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 target_area_obs 未覆盖
       [log] agent/search_retry: 站位 target_sub_1 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 target_sub_1 未覆盖
       [log] agent/search_exhausted: 目标区站位遍历完仍缺紫槽
       [log] agent/search_start: 目标区视觉搜索:橙槽
       [log] agent/search_retry: 站位 target_area_obs 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 target_area_obs 未覆盖
       [log] agent/search_retry: 站位 target_sub_1 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 target_sub_1 未覆盖
       [log] agent/search_exhausted: 目标区站位遍历完仍缺橙槽
       [log] agent/search_start: 目标区视觉搜索:黄槽
       [log] agent/search_retry: 站位 target_area_obs 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 target_area_obs 未覆盖
       [log] agent/search_retry: 站位 target_sub_1 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 target_sub_1 未覆盖
       [log] agent/search_exhausted: 目标区站位遍历完仍缺黄槽
       drift_red_300mm: 完成 1/6，落点误差均值 0.483mm / 最大 0.483mm
[PASS] s5_disambig（34s）
       S5: 完成 5/5，落点误差均值 0.482mm / 最大 0.614mm
[PASS] s6_small_angle（40s）
       主位块顶帧缘余量(px): red=195, yellow=835, blue=110, orange=104, green=837, purple=191
       wide 位块顶帧缘余量(px): red=646, yellow=323, blue=-397, orange=624, green=405, purple=-319
       S6: 完成 6/6，落点误差均值 0.597mm / 最大 0.642mm
       S6 六块全成——wide 子站位深查在 +5° 档位识别通过
[PASS] rot_initial_plus90（40s）
       ROT+90: 完成 6/6，落点误差均值 0.51mm / 最大 0.57mm
[PASS] arch_block_broken（43s）
       [log] agent/task_optical_centering: 找槽: 粗拍 (424.1,220.7)mm → 归中移位 (+0.1,-37.3)mm → 精拍 (424.1,220.6)mm
       [log] agent/search_start: 源区视觉搜索:红方块
       [log] agent/search_found: 站位 source_area_obs 找到红方块,记为源区首选观察位
       [log] agent/task_optical_centering: 表面找块: 粗拍 (364.2,-32.3)mm → 归中移位 (-59.8,+60.3)mm → 精拍 (364.2,-32.2)mm
       [log] agent/task_optical_centering: 表面复检: 粗拍 (424.6,220.7)mm → 归中移位 (+0.5,-36.9)mm → 精拍 (424.6,220.6)mm
       [log] agent/task_optical_centering: 找槽: 粗拍 (339.3,220.7)mm → 归中移位 (-84.8,-37.3)mm → 精拍 (339.1,220.6)mm
       [log] agent/task_optical_centering: 表面找块: 粗拍 (364.3,-152.0)mm → 归中移位 (-59.8,-59.4)mm → 精拍 (364.3,-152.2)mm
       [log] agent/task_optical_centering: 表面复检: 粗拍 (339.9,220.7)mm → 归中移位 (-84.1,-36.8)mm → 精拍 (339.7,220.6)mm
       [log] agent/task_optical_centering: 找槽: 粗拍 (509.3,220.6)mm → 归中移位 (+85.2,-37.4)mm → 精拍 (509.1,220.6)mm
       [log] agent/search_start: 源区视觉搜索:橙方块
       [log] agent/search_found: 站位 source_area_obs 找到橙方块,记为源区首选观察位
       [log] agent/task_optical_centering: 表面找块: 粗拍 (424.2,-32.2)mm → 归中移位 (+0.1,+60.5)mm → 精拍 (424.2,-32.2)mm
       [log] agent/task_optical_centering: 表面复检: 粗拍 (509.7,220.5)mm → 归中移位 (+85.7,-37.0)mm → 精拍 (509.6,220.5)mm
       [log] agent/task_optical_centering: 找槽: 粗拍 (509.4,295.7)mm → 归中移位 (+85.3,+37.7)mm → 精拍 (509.1,295.6)mm
       [log] agent/task_optical_centering: 表面找块: 粗拍 (484.2,-92.1)mm → 归中移位 (+60.1,+0.5)mm → 精拍 (484.2,-92.2)mm
       [log] agent/recovery_outcome: 第4步处置=failed: 携带状态无法确认，本步记失败（占用保留，不二次触碰）
       [log] agent/place_failed: 蓝→紫 异常（复测异常）
       [log] agent/task_optical_centering: 找槽: 粗拍 (339.2,295.6)mm → 归中移位 (-84.9,+37.6)mm → 精拍 (339.1,295.6)mm
       [log] agent/search_start: 源区视觉搜索:黄方块
       [log] agent/search_retry: 站位 source_area_obs 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 source_area_obs 未覆盖
       [log] agent/search_retry: 站位 source_sub_1 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 source_sub_1 未覆盖
       [log] agent/search_exhausted: 源区站位遍历完仍缺黄方块
       [log] agent/task_optical_centering: 找槽: 粗拍 (424.1,295.6)mm → 归中移位 (+0.1,+37.7)mm → 精拍 (424.1,295.6)mm
       [log] agent/task_optical_centering: 表面找块: 粗拍 (484.2,-152.1)mm → 归中移位 (+60.2,-59.5)mm → 精拍 (484.2,-152.2)mm
       [log] agent/task_optical_centering: 表面复检: 粗拍 (424.6,295.7)mm → 归中移位 (+0.6,+38.1)mm → 精拍 (424.6,295.7)mm
       ARCH-BLOCK: 蓝块档案贴边失配，完成 4/6（其余诚实失败）
       ARCH-BLOCK: 完成 4/6，落点误差均值 0.484mm / 最大 0.514mm
[PASS] arch_tray_broken（40s）
       ARCH-TRAY: 绿槽档案贴边失配，完成 6/6（其余诚实失败）
       ARCH-TRAY: 完成 6/6，落点误差均值 0.463mm / 最大 0.552mm
[PASS] s1a_rot_before_mapping（41s）
       S1a: 完成 6/6，落点误差均值 3.602mm / 最大 3.733mm
[FAIL] r2_source_partial（45s）
       R2 契约：主位外块 ['red', 'green']；各块可见站位 {'red': ['source_sub_1', 'source_sub_2'], 'yellow': ['source_area_obs'], 'blue': ['source_area_obs', 'source_sub_1'], 'orange': ['source_area_obs', 'source_sub_2'], 'green': ['source_sub_1', 'source_sub_2'], 'purple': ['source_area_obs']}
       错误首行: AssertionError('红 未入槽（on_table，块位 (-126.2,-131.9)mm）')
[PASS] f1_finals_single_stack（12s）
       F1 蓝入黄槽 + 青叠蓝全成（report/播报/承载真值/契约全过）
[PASS] split_mirror_7blocks（39s）
       镜像分裂契约：主位 ['green', 'orange', 'red', 'yellow']（4/6，红在主位） wide-only ['blue', 'purple']
       红块摆位：source_sub_1 可见 / 主源位不可见（局部 -0.161,-0.192）
       卡：红→蓝 / 绿→红 / 橙→紫 / 蓝→黄 / 黄→橙 / 紫→绿 / 青叠红
       [log] robot/obs_skip: 已在观察位 target_area_obs，跳过 goto
       [log] agent/search_start: 目标区视觉搜索:蓝槽
       [log] agent/search_found: 站位 target_sub_1 找到蓝槽,记为目标区首选观察位
       [log] agent/search_start: 源区视觉搜索:红方块
       [log] agent/search_retry: 站位 source_area_obs 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 source_area_obs 未覆盖
       [log] agent/search_found: 站位 source_sub_1 找到红方块,记为源区首选观察位
       [log] agent/search_start: 源区视觉搜索:橙方块
       [log] agent/search_found: 站位 source_area_obs 找到橙方块,记为源区首选观察位
       [log] robot/obs_skip: 已在观察位 target_sub_1，跳过 goto
       [log] agent/search_start: 源区视觉搜索:青方块
       [log] agent/search_retry: 站位 source_area_obs 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 source_area_obs 未覆盖
       [log] agent/search_found: 站位 source_sub_1 找到青方块,记为源区首选观察位
       SPLITM7: 镜像分裂七块全成——六槽排满 + 青叠红（XY 0.52mm）
[PASS] split_hazard_red_a（37s）
       契约：主位 ['blue', 'green', 'purple', 'yellow']（4/6） wide-only ['orange', 'red']
       卡：红→蓝 / 绿→红 / 橙→黄 / 黄→橙 / 蓝→紫 / 紫→绿 / 青叠红
       [diag] 任务后世界：青 state=in_slot pos=(454.8,265.8,26.6)mm 吸盘持有=无
       [log] agent/search_start: 目标区视觉搜索:红槽
       [log] agent/search_found: 站位 target_sub_1 找到红槽,记为目标区首选观察位
       [log] agent/search_start: 源区视觉搜索:青方块
       [log] agent/search_retry: 站位 source_area_obs 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 source_area_obs 未覆盖
       [log] agent/search_found: 站位 source_sub_1 找到青方块,记为源区首选观察位
       家族成员全成：六槽排满 + 青叠红（XY 0.57mm，红块在蓝槽）
[PASS] split_cross_red_green_a（36s）
       契约：主位 ['blue', 'green', 'purple', 'yellow']（4/6） wide-only ['orange', 'red']
       卡：红→橙 / 蓝→红 / 橙→黄 / 黄→绿 / 紫→蓝 / 绿→紫 / 青叠红
       [diag] 任务后世界：青 state=in_slot pos=(284.9,340.6,26.6)mm 吸盘持有=无
       [log] agent/search_start: 目标区视觉搜索:橙槽
       [log] agent/search_found: 站位 target_sub_1 找到橙槽,记为目标区首选观察位
       [log] agent/search_start: 源区视觉搜索:青方块
       [log] agent/search_retry: 站位 source_area_obs 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 source_area_obs 未覆盖
       [log] agent/search_found: 站位 source_sub_1 找到青方块,记为源区首选观察位
       家族成员全成：六槽排满 + 青叠红（XY 0.56mm，红块在橙槽）
[PASS] split_hazard_purple_profiled_b（36s）
       契约：主位 ['green', 'orange', 'red', 'yellow']（4/6） wide-only ['blue', 'purple']
       [注入] 补充档案: ['target_area_obs', 'target_sub_1']（模拟归中位档案采齐）
       卡：紫→橙 / 黄→紫 / 红→绿 / 绿→红 / 蓝→黄 / 橙→蓝 / 青叠紫
       [diag] 任务后世界：青 state=in_slot pos=(454.8,205.7,26.6)mm 吸盘持有=无
       [log] agent/search_start: 目标区视觉搜索:紫槽
       [log] agent/search_found: 站位 target_sub_1 找到紫槽,记为目标区首选观察位
       [log] agent/search_start: 源区视觉搜索:青方块
       [log] agent/search_retry: 站位 source_area_obs 空检出,1s 后原地重拍
       [log] agent/search_station_empty: 站位 source_area_obs 未覆盖
       [log] agent/search_found: 站位 source_sub_1 找到青方块,记为源区首选观察位
       家族成员全成：六槽排满 + 青叠紫（XY 0.51mm，紫块在橙槽）
共 19 场景：18 过 / 1 败；报告 data\task2_verify\20260930_011437\report.json
总耗时 880s；trace/证据在 data\task2_verify\20260930_011437\rig
