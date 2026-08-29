#pragma once

// 设备/主机共享的渲染契约（#924：#909 PR-B 生产内核）。
// 逐帧参数由 host 侧 FrameDesc 装配后整块上传；相机为 eye + u/v/w 基向量
//（与 PR-A CameraFrame 的 native 约定一致），不在此处做视图矩阵换算。

#include <cuda_runtime_api.h>
#include <optix.h>
#include <vector_types.h>

constexpr unsigned int RAY_TYPE_COUNT = 2;

// 解析面光源（主光的路径追踪等效形态：矩形面光，法线指向照射侧）
struct AreaLight {
    float3 corner;
    float3 edge_u;
    float3 edge_v;
    float3 normal;
    float3 emission;
};

// 设备侧逐帧 launch 参数（FrameParams，替代 #914 P0 的 ProbeLight/LaunchParams）
struct FrameParams {
    float4* color;
    float4* albedo;
    float4* normal;
    unsigned int width;
    unsigned int height;
    unsigned int samples;
    unsigned int frame_index;
    unsigned int max_depth;
    float3 eye;
    float3 camera_u;
    float3 camera_v;
    float3 camera_w;
    AreaLight key_light;
    float3 wrist_position;
    float3 wrist_emission;
    unsigned int wrist_on;
    float3 environment_bottom;  // 天空渐变下界（线性辐射量，已含强度缩放）
    float3 environment_top;
    OptixTraversableHandle traversable;
};

// 命中组数据（#955 扩展：UV + CUDA 纹理对象；#959 扩展：glTF PBR 四参数。
// 设备/host 共用，同一头文件编译，禁止手写镜像 struct，自然对齐由编译器保证）
struct HitGroupData {
    const float3* vertices;
    const float2* texcoords;        // 可空（网格无 UV 时 nullptr，不采样）
    float3 diffuse;
    cudaTextureObject_t texture;    // 0 = 无纹理
    unsigned int has_texture;       // 0/1
    cudaTextureObject_t roughness_texture;
    unsigned int has_roughness_texture;
    cudaTextureObject_t normal_texture;
    unsigned int has_normal_texture;
    float repeat_u;
    float repeat_v;
    // glTF metallic-roughness（#959）：(0, 1, 0, 0) = Lambertian 精确退化组
    float metalness;
    float roughness;
    float clearcoat;
    float clearcoat_roughness;
};

struct EmptyRecordData {};
