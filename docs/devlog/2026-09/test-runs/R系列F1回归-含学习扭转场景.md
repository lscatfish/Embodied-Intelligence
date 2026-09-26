════════ r1_triple_tray ════════
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
[PASS] r1_triple_tray（29s）
       R1 seq1 挪动位：主位 4/6 槽（offset=(-0.06, 0.105), yaw=+5°）
       R1 seq3 挪动位：主位 4/6 槽（offset=(-0.08, -0.04), yaw=-8°）
       R1 seq5 挪动位：主位 6/6 槽（offset=(0.0, 0.0), yaw=+0°）
       R1: 完成 6/6，落点误差均值 0.599mm / 最大 1.802mm
共 1 场景：1 过 / 0 败；报告 data\task2_verify\20260927_014135\report.json
════════ r2_source_partial ════════
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
[PASS] r2_source_partial（32s）
       R2 契约：主位外块 ['red', 'green']；各块可见站位 {'red': ['source_sub_1', 'source_sub_2'], 'orange': ['source_area_obs', 'source_sub_2'], 'yellow': ['source_area_obs'], 'green': ['source_sub_1', 'source_sub_2'], 'blue': ['source_area_obs', 'source_sub_2'], 'purple': ['source_area_obs']}
       R2: 完成 6/6，落点误差均值 0.32mm / 最大 0.722mm
共 1 场景：1 过 / 0 败；报告 data\task2_verify\20260927_014239\report.json
════════ r3_decoy_partial ════════
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
[PASS] r3_decoy_partial（25s）
       R3 契约：主位 4/6 槽；诱饵可见站位 ['target_area_obs', 'target_sub_1']
       R3: 完成 5/5，落点误差均值 0.572mm / 最大 1.802mm
共 1 场景：1 过 / 0 败；报告 data\task2_verify\20260927_014346\report.json
════════ r4_kitchen_sink ════════
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
[PASS] r4_kitchen_sink（32s）
       R4 契约：主位外块 ['red', 'green']；硬角度 ['red:+44°', 'orange:-38°', 'yellow:+25°', 'green:-15°', 'blue:+8°', 'purple:-44°']
       R4 seq1 挪动位：主位 4/6 槽（offset=(-0.06, 0.105), yaw=+5°）
       R4 seq3 挪动位：主位 4/6 槽（offset=(-0.08, -0.04), yaw=-8°）
       R4 seq5 挪动位：主位 6/6 槽（offset=(0.0, 0.0), yaw=+0°）
       R4: 完成 6/6，落点误差均值 0.702mm / 最大 2.082mm
共 1 场景：1 过 / 0 败；报告 data\task2_verify\20260927_014445\report.json
════════ r5_finals_stress ════════
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
[PASS] r5_finals_stress（12s）
       R5 seq1 挪动位：主位 4/6 槽，黄槽主位可见（offset=(-0.06, 0.105), yaw=+5°）
       R5 seq2 挪动位：主位 4/6 槽，黄槽主位可见（offset=(-0.08, -0.04), yaw=-8°）
       R5 2/2 全成：青蓝对心 0.37mm、底高差 30.0mm（最严扰动下叠放完整）
共 1 场景：1 过 / 0 败；报告 data\task2_verify\20260927_014552\report.json
════════ f1_finals_single_stack ════════
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
[PASS] f1_finals_single_stack（11s）
       F1 蓝入黄槽 + 青叠蓝全成（report/播报/承载真值/契约全过）
共 1 场景：1 过 / 0 败；报告 data\task2_verify\20260927_014653\report.json
════════ f1_learn_anchor_twist_follow ════════
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
[PASS] f1_learn_anchor_twist_follow（33s）
       学习会话完成：6 样本
       学习经验跟随 63.56° 扭转：对齐成功、2/2、青蓝对心 0.84mm
共 1 场景：1 过 / 0 败；报告 data\task2_verify\20260927_014754\report.json
