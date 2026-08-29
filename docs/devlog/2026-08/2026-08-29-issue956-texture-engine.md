# 2026-08-29 #956/#981 程序纹理生成器

## 变更

- 新增 Python 可插拔程序纹理注册表与 `TextureMap`/`TextureFamilySpec` 不可变资源。
- 按现有 WebGL 噪声数学实现 paper/steel v1，冻结 seed、尺寸、map 编码、`tile_size_m=0.9` 和资源 fingerprint。
- golden 测试锁定整图 SHA-256 与固定诊断像素；结果性图片和 JSON 不入库。

## 测试

- `uv run ruff check src/simulator/render/textures.py tests/simulator/render/test_textures.py`：通过。
- `uv run pytest tests/simulator/render/test_textures.py -q`：4 passed。

## 遗留

- #982 接入 RenderSnapshot、材质档案和 WebGL；#983 接入 OptiX/CUDA/native；#984 做跨后端和人工对拍验收。
