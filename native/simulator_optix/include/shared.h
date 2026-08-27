#pragma once

// 设备/主机共享的渲染契约（#924：#909 PR-B 生产内核）。
// 逐帧参数由 host 侧 FrameDesc 装配后整块上传；相机为 eye + u/v/w 基向量
//（与 PR-A CameraFrame 的 native 约定一致），不在此处做视图矩阵换算。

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

struct HitGroupData {
    const float3* vertices;
    float3 diffuse;
};

struct EmptyRecordData {};
