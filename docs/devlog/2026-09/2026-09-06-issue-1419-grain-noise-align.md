# 2026-09-06 出图颗粒/噪声对齐真机实测（issue #1419）

## 功能点

- **实测定参**：pack4_task2 连拍时域差分（MAD 稳健 + 梯度掩膜 + 亮度分箱）主口径 +
  空域高通交叉验证 → 白纸平场 σ_luma ≈ 1.0 DN（8-bit sRGB，JPEG 后）→ 换算
  grain ≈ 0.012（原拍脑袋值 0.003 的 4 倍）。实测记录：
  [docs/research/2026-09-06-真机传感器噪声实测.md](../../research/2026-09-06-真机传感器噪声实测.md)
- **grain 全链参数化**（镜像 #1414 通光量链路）：`mount.validate_grain`（0.0~0.05，
  默认 0.012）→ RenderState/快照 → CapturePayload → WebGL finish pass 逐帧
  uniform（光栅 + PT 两链）；渲染档案 camera 节持久化（缺键兼容旧档案按默认
  加载）；面板「出图颗粒」控件（GET/POST `/api/camera/grain` + save/reload 三端点）；
  设备档案整组覆盖节 + 启动装配（runner/app）。
- **OptiX 等价颗粒**：postprocess.cu 最终内核（NIS/BGR）输出分辨率、量化前加噪——
  sRGB 解码回线性域 += (hash−0.5)·2·grain 再编码（与 WebGL finish.js 同公式同
  语义同点）；选型理由（NIS 档渲染分辨率 < 输出分辨率，tone_map 内核加噪会被
  超分平滑；adapter numpy 拿不到线性域语义点）落 #1419 评论。grain=0 分支整段
  跳过，像素级不变红线。

## 对比图（验收：同机位平场块方差并列）

![grain 对比](assets/1419-grain-compare.png)

左：真机实拍白纸平场块（参考帧 00_20260801114035405.jpg 任务卡纸面 256² 块）；
中：仿真默认 grain=0.012（OptiX quality 档，最平 256² 块）；右：仿真 grain=0
（颗粒关闭对照）。三图同一度量（research 口径 2：高斯 σ=2 高通 + MAD 稳健
方差——实拍平场的纸纹/折痕/渐晕低频结构会淹没普通 var（实测同块普通
var=218 DN²），高通 + MAD 后只剩像素级噪声）：**实拍 1.09 / 仿真默认 1.03 /
关闭 0.00 DN²**——默认档把 σ_luma ≈ 1 DN 的真机噪声水平搬进了出图链。

## 测试

- `uv run pytest tests/ -q`：**3132 passed / 17 skipped / 0 failed**（首轮 1 failed → 两轮加固后全绿
  ——唯一失败 = 本票 OptiX 颗粒锚；两轮加固：① 同文件曝光锚 exposure=2.0 运行态
  残留带偏 → 锚自带 exposure 归位/恢复；② 「最平块」选中黄块贴纸面，方块物理
  沉降微移在差图单边翻色（B +39 DN 离群）拉爆普通 var → 选块加低饱和约束
  （中性表面）+ 差图高斯高通剥低频漂移 + MAD 稳健方差拒边缘翻像素——教训：
  方差类锚必须防「平但会动」的内容，运动污染有低频与边缘高频两种形态）
- GPU 双端锚（render_testkit 单一实现同阈值）：grain 0.02 vs 0 最平 128² 块
  Δ方差 / 亮度自适应期望（oetf' 解析 oracle）比值带宽 [0.4, 2.5] + 两帧差图
  固定模式相关 > 0.5——WebGL PT / OptiX 各自层内锚定（跨引擎不做逐像素 diff）
- `node --test tests/simulator/panel_js/*.test.mjs`：149 passed（新增 grain.test.mjs
  3 例 + post.test.mjs 颗粒参数化 3 例）
- `uv run pytest native/simulator_optix/tests -q`：69 passed（desc 结构校验 + payload）
- 新增 pytest：test_panel_grain.py（端点全组）+ profile_store（缺键兼容/越界/
  merge 单键）+ state/protocol/params 运行值直传
- #1420 检出回归随全量绿（默认颗粒 0.012 不破坏六色检出——默认值改动红线达标）
- `uv run ruff check src/ tests/`：All checks passed

## 遗留

- 暗场帧缺失（#745 补拍）：暗部噪声无实测，单参数模型未外推亮度依赖；
  色度噪声（B 通道高约 10%）未建模（保持亮度加性单参数，色检安全口径）
- OptiX 侧镜头暗角仍缺失（#1419 范围外——WebGL finish 的 vignette 无双端对齐票）
- 面板真浏览器走查（颗粒旋钮 + 档案切换回读）待 owner 人工验收
