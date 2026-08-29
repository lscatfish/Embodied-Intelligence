# 2026-08-29 #956/#984 集成收口

## 变更

- 确认 `tools/optix_probe/results_*/` 覆盖结果性图片、JSON、Markdown；解除跟踪历史结果 JSON/Markdown。
- 删除 JS paper/steel 程序纹理生成器，统一由 Python 规范资源供 WebGL/OptiX 消费。
- WebGL Capture 复用单次请求中的 surface texture 增量通道；纹理材质切换按资源绑定变化显式重建 native 静态目录。
- 清理 CapturePayload 重复字段、补齐可插拔注册表元数据校验，并将缺失 binding/纹理规范版本改为显式错误。

## 遗留

- 面板观察窗暂保材质标量路径，不引入第二套表面纹理生成或网络旁路；simulator render 非 GPU 回归 98 passed，真实 WebGL 24 passed，真实 OptiX GPU 闸 4 passed。
