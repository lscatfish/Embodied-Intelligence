# 2026-09-01 issue #1118：scene 层「工作台局部系→托盘局部系」逆 yaw 变换收敛唯一实现

分支 `fix/issue1118-tray-local-point`（基于 sim，PR 合入 sim）。

## 问题与修复

全仓静态扫描票（复查已判真）：「槽心相对托盘中心 + 逆 yaw 旋转」公式
（`c·dx+s·dy, −s·dx+c·dy`）在 `scene/index.js` applyView（槽色块摆位，#752 PR-1
引入）与 `scene/textures/tray_print.js` trayRingLayout（打印环版式，拟真渲染链
c94e649f 引入时复制）各写一份，违反根 AGENTS.md「同一功能禁止重复实现」；当前两处
同式无现行 bug，风险是托盘局部系口径演进时漏改一处 → 同一帧视图里槽色块与打印环
decal 相对错位，误导以打印纹为参照的对位判断。

实现前核实：#1090（Python 侧 world/coords.py 同族收敛，尚 OPEN 未修，无在途 PR
冲突）；复查结论明确 `panel_logic.js` submitLocal / trayRiderOffsets 两个同型实例
**不并入本票**，遵守票面范围。

### 修复

- 新建 `scene/coords.js`：纯函数 `trayLocalPoint(tray, x, y)` 唯一实现（相对托盘
  中心平移 + 绕托盘 yaw 逆旋转），文件头注明与 Python `world/coords.py`
  base_to_table 同一数学模型、坐标系权威约定出处。命名与签名沿用复查建议
  （`trayLocalPoint(tray, x, y)` 带位姿对象，好过五个裸参数的通用签名——票面内
  只此一个用途，通用化反而损调用点可读性且会诱导越票并入 panel_logic 实例）。
- `index.js` applyView 槽色块段、`tray_print.js` trayRingLayout slots 映射两处
  委托同调；公式逐字节搬入，行为逐位不变。
- `src/simulator/AGENTS.md` scene/ 文件清单登记 coords.js。

### 可读性评估（相对内联公式）

调用点从 6 行三角函数运算变成 1 行具名调用，变换语义由函数名 + coords.js 模块
docstring 承担；原先 tray_print.js 注释「与 applyView 同一变换」的口头承诺变成
同一实现的机械事实。净提升。

## 测试

- 既有 `tests/simulator/panel_js/textures.test.mjs` **零改动**：trayRingLayout 用例
  （yaw=0 纯平移 / yaw=90° 逆旋转回原网格）从公开接口继续锁住该变换——收敛后同一
  数学一处实现、一处锁，不新增 coords.test.mjs 重复锁（tests/AGENTS.md「同一生产
  数学只锁一层」）。
- `node --test "tests/simulator/panel_js/*.test.mjs"`：106 pass / 0 fail。
- Python 侧无改动，pytest 不受影响。

## 遗留

- #1090（Python 侧 coords.py 之外三处手写）仍 OPEN，与本票同族，待独立修复。
