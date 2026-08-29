# OptiX PBR 材质：glTF microfacet BRDF 与 MIS 光传输（#959）

OptiX closest-hit 从 Lambertian 升级为 **glTF metallic-roughness 标准 microfacet BRDF**（GGX + height-correlated Smith + Fresnel-Schlick + 能量守恒 diffuse 混合 + clearcoat 第二 lobe），真相源锚在 glTF spec 而非 three.js 内部实现（WebGL 侧权威出图走 three-gpu-pathtracer，同为 glTF 材质的物理解，两渲染器在数学层对齐，残余差异由人工拟真闸吸收）。光传输为**面积光 NEE × BSDF 采样的 MIS（power heuristic）双侧采样**：BSDF 采样 ray 对面积光的命中贡献经 `__miss__radiance` 内解析 ray-rect 求交计入（面积光非场景几何，命中它的 ray 必 miss 场景，无遮挡分支）；腕部点光保持纯 NEE（点光 PDF 为 delta，不参与 MIS）。`max_depth=4` 契约不变，depth≥2 起按 throughput 做 Russian roulette（无偏化固定截断）。环境光不建 IBL 重要性采样（均匀渐变无高频细节，收益为零）；three-gpu-pathtracer 的 `filterGlossyFactor` 属有偏降噪启发式，不复刻。

两条防回归锚点：固定色/六色材质以参数组 (metalness=0, roughness=1, clearcoat=0) 进入，BRDF 求值/采样在该组下**精确退化**为 Lambertian（oracle 锁死），保证 #948 级色相漂移不在直照路径复发；性能 SLA（200ms mean / 220ms P95）不可动，PBR 成本超红线时授权重调档内 spp/分辨率并重跑验证矩阵（档位语义见 CONTEXT.md「OptiX 渲染档」）。
