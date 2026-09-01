# 2026-09-01 OptiX 材质热更新名实修正与 SBT patch 正向覆盖（#1148）

## 背景与历史成因

- #959（4029672f）实现材质 SBT 增量 patch：当时材质档案无纹理绑定，painted_steel↔white_paper 只变 PBR 参数，`materials_patchable` 判可 patch，测试 `test_material_change_patches_sbt_without_reprepare` 正确锁定 patch 路径（prepare==1、update_materials==1）。
- 同日 #956 native 侧（da58add9）把表面程序纹理绑定（albedo/roughness/normal texture_id）带进 `MaterialDesc`：table 三档纹理绑定互异（painted_steel=steel / white_paper=paper / reflective=无），档案切换恒变纹理绑定 → `materials_patchable` 恒返回原因 → patch 分支面板场景不可达。该提交把测试断言就地改成 re-prepare（prepare==2、无 update_materials），但测试名、docstring、renderer.py/params.py 模块 docstring 均未同步——名实不符由此而来（#1148 扫描发现并复查属实）。

## 本次改动

- `src/simulator/render/optix/renderer.py`：模块 docstring 与 `render` 内注释如实化——删「面板切 table/tray_board 档案属此类走 update_materials」的错误断言，写明现档案目录下档案切换恒走 re-prepare、patch 快路径面向「同纹理族仅参数变化」组合。
- `src/simulator/render/optix/params.py`：模块 docstring 删过时的「材质档案的程序纹理族不进 native（steel/paper 纹理归 #956）」（da58add9 后表面纹理已进 native）。
- `tests/simulator/render/optix/test_optix_renderer.py`：
  - `test_material_change_patches_sbt_without_reprepare` → `test_material_switch_with_texture_change_reprepares`（断言不变，名实一致）；
  - `test_material_patch_keeps_texture_chain` → `test_material_reprepare_resends_all_textures`（同上）；
  - 新增 `test_param_twin_switch_patches_sbt_without_reprepare`：注入 steel 族参数孪生档案（`MaterialCatalog` 公开构造 + `dataclasses.replace`），正向驱动 patch 分支——断言不重 prepare、payload PBR 四参/纹理绑定逐位正确、纹理链零重发（指纹表不清）、patch 状态提交后重复渲染零调用；
  - `test_reprepare_clears_fingerprints_and_resends_all` docstring 修正过时的「材质切换已走 patch 不再触发」。
- `tests/simulator/render/optix/test_params.py`：`test_material_switch_changes_params_not_structure` → `test_material_switch_changes_params_and_rejects_patch`，docstring 修正（原「纹理绑定不变（patch 兼容）」与断言 `is not None` 正相反），补纹理绑定变化显式断言。

## 决策记录

- **不删 patch 分支**：wheel 契约（`materials_patchable`/`update_materials`）有 native 闸测试（失败回滚/零变化短路/计时分段），adapter 分支是 #959 交付能力，由新增正向测试锁死防回归；未来档案组合可达即生效。
- **不调整档案纹理族**（复查建议 3）：table 三档纹理族选择是拟真决策（#743 对拍真机照片），`simulator_materials/` 为 WebGL/OptiX 双端共享真相源，为性能改档案牺牲拟真是产品决策，超出本票；已在 docstring 写明「当前档案设计下走 re-prepare」的预期，赛事若需切档零卡顿再评估。

## 测试结果

- `uv run pytest tests/simulator/render/optix/ -q`：58 passed（含 GPU 契约/perf 档）。
- 变异验证：临时禁用 patch 分支（恒 re-prepare）→ `test_param_twin_switch_patches_sbt_without_reprepare` 立即失败（prepare 2≠1），证明正向覆盖有效——#1148 担心的「分支被删测试仍全绿」不再成立。
- `uv run ruff format --check` / `ruff check`：通过。

## 遗留

- 面板切档的 ~百毫秒级 GAS 重建卡顿在现档案目录下依旧存在（拟真优先的设计取舍）；若赛事演练确认需零卡顿，开新票评估档案纹理族共享或 native 侧 SBT texture 绑定 patch。
