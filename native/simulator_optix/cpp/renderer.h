#pragma once

// NativeRenderer：OptiX sm_120 生产渲染内核（#924：#909 PR-B sidecar wheel）。
// 生命周期 = 构造（档位资源一次分配）-> prepare(静态场景) -> render_frame(逐帧)
// -> close（幂等）；不修改 src/simulator 组合根，不实现后端选择（PR-C）。

#include <array>
#include <memory>
#include <string>
#include <unordered_map>
#include <vector>

struct RenderResult {
    std::vector<unsigned char> pixels;  // BGR，output_width * output_height * 3
    std::unordered_map<std::string, double> timings_ms;
};

// 运行期能力探测结果（probe_runtime：driver/runtime/GPU 架构，不创建 renderer）
struct RuntimeProbe {
    bool available{};
    std::string gpu;
    std::string cuda_runtime;
    std::string cuda_driver_api;
    std::string compute_capability;
    std::string optix;
    std::string reason;  // 空串 = 无故障
};

// 静态场景描述（prepare 输入：唯一网格 + 材质目录，网格按索引被实例引用）
struct MeshInput {
    std::string id;
    std::vector<float> vertices;   // 三角面汤（3 float/顶点，个数 %3==0 且 >=9）
    std::vector<float> texcoords;  // 可选 UV（2 float/顶点；空 = 无 UV，非空须与顶点数一致）
};
struct MaterialInput {
    std::string id;
    std::array<float, 3> diffuse;  // 线性反照率
    std::string texture_id;        // 纹理绑定（空串 = 无纹理；像素经 update_textures 独立同步）
    std::string roughness_texture_id;
    std::string normal_texture_id;
    // glTF metallic-roughness PBR 参数（#959，[0,1] 标量；(0,1,0,0) = Lambertian 精确退化组）
    float metalness = 0.0f;
    float roughness = 1.0f;
    float clearcoat = 0.0f;
    float clearcoat_roughness = 0.0f;
    float repeat_u = 1.0f;
    float repeat_v = 1.0f;
};

// 纹理像素描述（#955 update_textures 输入；sRGB RGB8，native 上传时转 uchar4）
struct TextureInput {
    std::string id;
    unsigned int width;
    unsigned int height;
    std::vector<unsigned char> bytes;  // 逐行紧密 R8/RGB8
    unsigned int channels;
    std::string encoding;
    std::string color_space;
    std::string map_type;
    std::string fingerprint;          // 64 位十六进制资源身份（短路重复上传）
};

// 逐帧描述（render_frame 输入：实例位姿 + 相机 + 解析光 + 环境天空）
struct InstanceInput {
    unsigned int mesh;      // 静态网格表索引
    unsigned int material;  // 静态材质表索引
    std::array<float, 12> transform;  // 3x4 行主序（OptixInstance 布局）
};
struct CameraInput {
    std::array<float, 3> eye;
    std::array<float, 3> u;
    std::array<float, 3> v;
    std::array<float, 3> w;
};
struct AreaLightInput {
    std::array<float, 3> corner;
    std::array<float, 3> edge_u;
    std::array<float, 3> edge_v;
    std::array<float, 3> normal;
    std::array<float, 3> emission;
};
struct FrameInput {
    std::vector<InstanceInput> instances;
    CameraInput camera;
    AreaLightInput key_light;
    std::array<float, 3> wrist_position;
    std::array<float, 3> wrist_emission;
    bool wrist_on;
    std::array<float, 3> environment_bottom;
    std::array<float, 3> environment_top;
    // 通光量（线性域曝光增益，#1414）：tone mapping 前乘；1.0f = 恒等直通
    float exposure = 1.0f;
    // 出图颗粒（线性域均匀亮度噪声 ±，#1419）：最终内核 tone map 后加噪；
    // 0.0f = 关闭颗粒（像素级直通红线）
    float grain = 0.0f;
};

// 模块级能力探测：不创建隐藏全局 renderer，不抛预期环境缺失（结构化返回）
RuntimeProbe probe_runtime();

class NativeRenderer {
public:
    NativeRenderer(
        unsigned int width,
        unsigned int height,
        unsigned int output_width,
        unsigned int output_height,
        unsigned int samples
    );
    ~NativeRenderer();

    NativeRenderer(const NativeRenderer&) = delete;
    NativeRenderer& operator=(const NativeRenderer&) = delete;

    void prepare(const std::vector<MeshInput>& meshes, const std::vector<MaterialInput>& materials);
    RenderResult render_frame(const FrameInput& frame);
    void update_textures(const std::vector<TextureInput>& textures);
    // 材质参数增量热更新（#959）：只 patch 变化材质的 SBT 数值字段，不重建 GAS/IAS；
    // 材质数量/纹理绑定与已 prepare 目录不一致即抛错（调用方改走 prepare）
    void update_materials(const std::vector<MaterialInput>& materials);
    void close();

    std::unordered_map<std::string, double> cold_start_timings() const;
    std::unordered_map<std::string, std::string> environment() const;

    unsigned int output_width() const;
    unsigned int output_height() const;

private:
    class Impl;
    std::unique_ptr<Impl> impl_;
};
