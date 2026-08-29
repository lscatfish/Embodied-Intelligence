# 2026-08-29 native 构建导出 compile_commands.json

## 变更点

- `native/simulator_optix/pyproject.toml`：`cmake.args` 追加 `-DCMAKE_EXPORT_COMPILE_COMMANDS=ON`。
  wheel 构建随 CMake 在 `build/{wheel_tag}/` 导出 `compile_commands.json`（cl/nvcc 真实编译参数），
  供编辑器 IntelliSense 经 `C_Cpp.default.compileCommands` 直接消费，替代为 native 代码单独维护
  一套 CMake/MSVC 编辑器状态。不影响任何构建闸与产物行为。

## 测试结果

- `vsdev uv build --project native/simulator_optix --wheel`：成功，compile_commands.json 生成
  （3 条目：`cpp/bindings.cpp`、`cpp/renderer.cpp` → cl.exe 14.50；`cuda/postprocess.cu` → nvcc 12.9）。
- `uv run --with ./dist/*.whl pytest native/simulator_optix/tests -v`：67 passed（含原生闸，GPU 实测）。

## 遗留问题 / 下一步

- 主仓库侧需跑一次 `vsdev uv build --project native/simulator_optix --wheel` 生成主仓库的
  compile_commands.json；`.vscode/settings.json`（gitignore，本地配置）追加
  `"C_Cpp.default.compileCommands"` 指向它。
- CMake Tools 插件扫描不到 VS2026（本机 vswhere 3.1.7 过旧 + VS 装在 D:\VS 未入其注册表视野），
  与本次变更无关；如需插件化构建再治本（更新 VS Installer）。
