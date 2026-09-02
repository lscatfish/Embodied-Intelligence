# 2026-09-02 issue #1064：/api/images/{filename} 路径越界校验封堵穿越

## 背景与结论

issue #1064 复查结论属实（真问题）。`gui/api/media.py::get_image` 自初版
`6d18046a` 起就是裸拼接 `Path(config.image_dir) / filename`，无归一化/越界校验。
Windows 下 `\` 是路径分隔符，实测 HTTP 层四形态全打通：

- `..%5C..%5C<file>`（及裸 `..\`、`%2e%2e` 编码点）→ 逐级上跳读目录外任意文件
- `C:%5CWindows%5Cwin.ini` 盘符绝对路径注入 → pathlib 拼接遇绝对路径整体重置

修复前用仓库既有 HTTP 测试装配实证：四形态全部 200 读出目录外/任意盘符文件；
正常图片端点本设计初衷只是给 ArmSnapshot/HomographyView/ColorCalibView 回传目录内
图片，路径注入从未纳入考量。同库 `gui/logs/reader.py::_resolve_file` 已有
`resolve() + relative_to()` 越界拒绝范式，本端点属漏网。

## 变更

- 新增 `src/embodied_agent/gui/path_utils.py`：公开纯函数 `resolve_within(base_dir, name)`
  ——目录内按名解析 + 越界拒绝唯一实现（越界返回 `None`，不抛异常不泄露路径信息），
  满足「同一功能禁止重复实现」：日志读取与图片端点共同消费，不各自手抄
- `gui/logs/reader.py::_resolve_file` 收敛到 `resolve_within`（行为零变化：越界仍返回
  `None` → `read_tail`/`read_before` 返回空）
- `gui/api/media.py::get_image` 用 `resolve_within` 解析，越界/不存在一律 404
  （与「图片不存在」同语义，不泄露越界事实）；ETag/304/200 语义不变
- 新增 `tests/embodied_agent/gui/test_image_etag.py::TestImagePathSafety`：走公开 HTTP
  接口锁定 `%5C` 穿越、裸 `..\` 穿越、`%2e%2e` 编码穿越、盘符绝对路径注入 404，
  正常文件仍可访问
- 更新 `src/embodied_agent/gui/AGENTS.md` 结构地图登记 `path_utils.py`

## 测试结果

- ruff check / ruff format：全绿
- 既有 ETag 语义（200/304/404/ETag 刷新）+ 新增安全测试 + 日志读取：31 passed
- gui 全子集：329 passed

全部通过，无跳过。

## 遗留 / 观察

- `calibration/placement/correction.py::_validate_placement_correction` 也有同款
  `resolve() + relative_to()` 越界拒绝，但归属更深层领域模块、语义是持久化证据
  sha256 完整性校验（越界抛 `RuntimeConfigError`），gui 工具被它反向 import 违反
  依赖方向，故不纳入本次收敛（勿过度设计）。
