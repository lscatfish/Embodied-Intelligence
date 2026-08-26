#pragma once

#include <optix.h>
#include <vector_types.h>

constexpr unsigned int RAY_TYPE_COUNT = 2;

struct ProbeLight {
    float3 corner;
    float3 edge_u;
    float3 edge_v;
    float3 normal;
    float3 emission;
};

struct LaunchParams {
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
    ProbeLight key_light;
    float3 wrist_position;
    float3 wrist_emission;
    OptixTraversableHandle traversable;
};

struct HitGroupData {
    const float3* vertices;
    float3 diffuse;
};

struct EmptyRecordData {};
