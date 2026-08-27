# 人工拟真闸记录（#926 / PR-D，2026-08-27）

固定 fixture：`default_world(seed=42)` 初始拍照位（含托盘/任务卡全场景）+
默认光照（default 档 + 腕部光开）+ 默认材质 + 零畸变；对照 = 真机反伽马参照图
（仓库外 `data/benchmark_photos/degamma/`）。一次导出五张：WebGL pathtrace
（16 采样，当前缺省后端）+ OptiX performance/balanced/quality/reference。

**样图不入库**（一次性 debug 图，按 #926 票面纪律；如需复验按上述 fixture 重导）。
裁决结论回写 issue #926：任务卡内容缺失为**功能级**差距（任务一
`capture_task_card()` → `analyze_scene()` 大模型读卡链路在 OptiX 下无卡可读），
与档位无关——人工闸全档位不通过，缺省保持 `backend: webgl`；次要观感差距
（steel/paper 程序纹理、metalness/roughness 光泽）与施工方向见缺陷票 #947。
档位间观感：performance 边缘轻 NIS halo/软化；balanced/quality 干净；reference
最锐。色相/阴影/中央亮斑与参照一致性三档等价。
