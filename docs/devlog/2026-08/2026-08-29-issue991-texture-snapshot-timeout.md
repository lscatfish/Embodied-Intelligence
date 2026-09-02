# issue #991：test_sim_cli 成批就绪超时（程序纹理首算卡 run_sim 启动）

## 根因

`run_sim` 的 `on_started` 前要完成面板预览 prepare（ADR 0025 决策 3），prepare 内首次
`RenderState.snapshot()` 会对所有带纹理声明的激活材质现算程序纹理（#956，经 #987 于
2026-08-29 合入 building）。默认激活材质 `painted_steel`(steel) + `tray_default`(paper)
都带纹理，本机首算 paper 2048² fbm ≈ 7.0s + steel ≈ 1.0s，共 ~8.3s > 测试 5s 就绪窗口。

纹理缓存是进程级的：xdist 每个 worker 各吃一次首算 → 11 个 run_sim 集成测试全挂；
`-n0` 单进程全文件只挂第一个（其余命中缓存）。CI（windows runner）首算更快故绿。
插桩证据见 [issue 991 评论](https://github.com/lscatfish/Embodied-Intelligence/issues/991#issuecomment-5462213109)。

## 修复（双管齐下）

1. **生成数学提速（位级一致）** `src/simulator/render/textures.py`：
   - `_value_noise`：哈希从「每像素 4 次」提到唯一角点网格算一次、像素侧 fancy-index
     查表 + 原样双线性插值（各纹理族频率低，角点域远小于像素域）
   - `_paper` 浅渍：归一化距离 d > 4.5 时 `stain·0.53 < 2⁻⁵⁴`，float64 中乘法恒等
     ——椭圆窗口化更新，窗口外像素位级不变
   - 效果（本机）：paper 7.0s→2.7s、steel 1.0s→0.56s；**四个指纹全部不变**
     （`test_textures.py` 指纹断言零改动通过）
2. **测试不吃首算** `tests/simulator/test_sim_cli.py`：
   - autouse fixture 注入无纹理激活材质 `{"table": "reflective"}`（替身渲染器
     FakeJpegRenderer 不消费纹理字节；面板 GET 用 `active.get()` 缺键安全）
   - `test_run_sim_render_state_receives_materials` 保持真实档案断言，启动前经公开
     API `generate_surface_texture("paper")` 预热进程缓存（生成成本移出 5s 窗口）

## 测试结果

- `tests/simulator/render/test_textures.py` + `test_state.py`：7 过（指纹锁零改动）
- `tests/simulator/test_sim_cli.py`：单进程 17 过（18.7s）；xdist auto 连续两轮 17 过
  （9.0s / 7.7s）——修复前 11 挂 6 过
- 受影响面回归 `render/`（含真实 GPU 出图组）+ `test_panel_materials/lighting/optix_profile`：
  156 过（2m55s）
- ruff check / format 通过

## 遗留

- 生产 `embodied-sim` 冷启动仍有一次 ~3.3s 纹理预热（进程缓存后免）；如需 <1s 启动，
  属 #956 spec 层决策（如降低分辨率），不在本修复动
