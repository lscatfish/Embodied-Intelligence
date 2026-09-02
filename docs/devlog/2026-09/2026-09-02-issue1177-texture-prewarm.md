# issue #1177：RenderState.snapshot 冷成本击穿 VmClient 超时——testkit 构造期预热程序纹理

## 根因（实测修正 issue 归因）

`tests/simulator/test_vision_server.py` 文件级 xdist 并发下偶发失败，客户端报
`ConnectionError: ... 通信失败: `（asyncio.TimeoutError）。探针定位（building）：

```
import=0.404  placeholder1=0.024  snap1=2.889  snap2=0.001
table(steel) gen1=0.513  tray_board(paper) gen1=2.325
```

- **真正的 ~2.9s 冷成本是程序表面纹理首算**（paper 2048² fbm ~2.3s + steel ~0.5s，
  经公开 API `generate_surface_texture` 生成），**不是** issue 原判定的任务卡占位
  纹理——占位卡 240×180 绘制实测仅 ~24ms，且本就不进缓存、就是便宜的。
- 纹理注册表 `DEFAULT_TEXTURE_REGISTRY` 是**进程级**缓存：每个 xdist worker 只吃
  一次首算，哪个测试先走到 snapshot 谁付这笔钱（issue 中「每测试新实例重付一次」
  亦不成立）。
- 生产 runner 在选后端/prepare 阶段就已付掉冷成本、之后才起 vision TCP 对外就绪
  （ADR 0025 决策 3「正式 CAPTURE 不承担冷启动成本」）；而 `test_vision_server.py`
  的 rig 走 `make_capture_service` 后从不调 `prepare()`，首帧 snapshot 落在第一个
  CAPTURE 的 VmClient 超时窗口内，16 worker 并发争 CPU 时 5s deadline 被击穿。
- 与 #991 同源（当时只修了 `test_sim_cli`：数学提速 + 注入无纹理材质/显式预热），
  vision server 这条共享路径漏了。

## 修复

- `tests/simulator/render_testkit.py`：`make_capture_service` 构造时新增
  `_prewarm_surface_textures`——经公开接口读激活材质（`RenderState.view()`），对
  声明了程序纹理的表面调 `generate_surface_texture(族, 版本)` 预热进程级缓存。
  行为：每 worker 第一次构造服务真算一次（~2.9s），此后该 worker 任何测试构造/
  snapshot 全部命中缓存；冷成本从「CAPTURE 的客户端 deadline 窗口内」移到「任何
  server 起来之前」。不调 renderer.prepare、不改快照内容与指纹，全公开接口。
- `tests/simulator/test_vision_server.py`：rig 的 VmClient timeout 由 15s 收回 5s，
  并改正注释里「任务卡占位纹理 ~3.4s」的错误归因。

## 测试结果

- `tests/simulator/test_vision_server.py`：xdist auto 连续三轮全过（9 passed，21~27s）
- 面板渲染 + vision 受影响面（panel_materials/lighting/distortion + vision_server）：
  xdist auto 34 passed
- 兼容性（纹理指纹 / state / card_texture / runner「prepare 先于 TCP」接线
  test_sim_cli）：37 passed
- ruff check / format：通过

## 遗留问题

- 生产 `embodied-sim` 冷启动仍有一次 ~2.9s 纹理预热（进程缓存后免）；如需 <1s
  启动属 #956 spec 层决策（如降低分辨率），不在本修复动。
- issue #1177 归因已在评论区回写修正（程序表面纹理，非占位卡；方向 2
  「CardTextureService 跨实例共享缓存」为无效方向）。
