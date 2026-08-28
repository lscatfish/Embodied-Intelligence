// 路径追踪设备程序（#924：#914 P0 内核迁移，4 反弹契约不变）。
// 逐帧参数（FrameParams）由 Python 侧 frame_desc 装配上传；环境天空渐变、
// 腕部光开关为生产参数，P0 的硬编码常量已删除。

#include "shared.h"

#include <cuda_runtime.h>
#include <optix_device.h>

extern "C" {
__constant__ FrameParams params;
}

struct RadiancePayload {
    float3 attenuation;
    float3 radiance;
    float3 next_origin;
    float3 next_direction;
    float3 first_albedo;
    float3 first_normal;
    unsigned int seed;
    unsigned int depth;
    bool done;
};

static __forceinline__ __device__ float3 add(float3 a, float3 b) {
    return make_float3(a.x + b.x, a.y + b.y, a.z + b.z);
}

static __forceinline__ __device__ float3 sub(float3 a, float3 b) {
    return make_float3(a.x - b.x, a.y - b.y, a.z - b.z);
}

static __forceinline__ __device__ float3 mul(float3 a, float b) {
    return make_float3(a.x * b, a.y * b, a.z * b);
}

static __forceinline__ __device__ float3 mul(float3 a, float3 b) {
    return make_float3(a.x * b.x, a.y * b.y, a.z * b.z);
}

static __forceinline__ __device__ float dot3(float3 a, float3 b) {
    return a.x * b.x + a.y * b.y + a.z * b.z;
}

static __forceinline__ __device__ float3 cross3(float3 a, float3 b) {
    return make_float3(a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x);
}

static __forceinline__ __device__ float3 normalize3(float3 value) {
    return mul(value, rsqrtf(fmaxf(dot3(value, value), 1.0e-20f)));
}

// sRGB → 线性（IEC 61966-2-1 官方传递函数；#955：device 侧唯一转换点，不依赖
// 驱动隐式色彩转换，与 params.py/_srgb_to_linear 同口径）
static __forceinline__ __device__ float srgb_to_linear_channel(float channel) {
    return channel <= 0.04045f ? channel / 12.92f : powf((channel + 0.055f) / 1.055f, 2.4f);
}

static __forceinline__ __device__ float3 srgb_to_linear(float3 value) {
    return make_float3(srgb_to_linear_channel(value.x), srgb_to_linear_channel(value.y), srgb_to_linear_channel(value.z));
}

static __forceinline__ __device__ unsigned int tea(unsigned int value0, unsigned int value1) {
    unsigned int sum = 0;
    for (unsigned int round = 0; round < 4; ++round) {
        sum += 0x9e3779b9;
        value0 += ((value1 << 4) + 0xa341316c) ^ (value1 + sum) ^ ((value1 >> 5) + 0xc8013ea4);
        value1 += ((value0 << 4) + 0xad90777d) ^ (value0 + sum) ^ ((value0 >> 5) + 0x7e95761e);
    }
    return value0;
}

static __forceinline__ __device__ float random_float(unsigned int& seed) {
    seed = 1664525u * seed + 1013904223u;
    return static_cast<float>(seed & 0x00ffffffu) / static_cast<float>(0x01000000u);
}

static __forceinline__ __device__ void pack_pointer(void* pointer, unsigned int& high, unsigned int& low) {
    const auto value = reinterpret_cast<unsigned long long>(pointer);
    high = static_cast<unsigned int>(value >> 32);
    low = static_cast<unsigned int>(value & 0xffffffffu);
}

static __forceinline__ __device__ void* unpack_pointer(unsigned int high, unsigned int low) {
    const auto value = (static_cast<unsigned long long>(high) << 32) | static_cast<unsigned long long>(low);
    return reinterpret_cast<void*>(value);
}

static __forceinline__ __device__ RadiancePayload* radiance_payload() {
    return reinterpret_cast<RadiancePayload*>(unpack_pointer(optixGetPayload_0(), optixGetPayload_1()));
}

static __forceinline__ __device__ void make_basis(float3 normal, float3& tangent, float3& bitangent) {
    tangent = normalize3(fabsf(normal.x) > 0.5f ? cross3(make_float3(0.0f, 1.0f, 0.0f), normal)
                                                 : cross3(make_float3(1.0f, 0.0f, 0.0f), normal));
    bitangent = cross3(normal, tangent);
}

static __forceinline__ __device__ float3 cosine_hemisphere(float3 normal, unsigned int& seed) {
    const float radius = sqrtf(random_float(seed));
    const float angle = 6.28318530718f * random_float(seed);
    const float x = radius * cosf(angle);
    const float y = radius * sinf(angle);
    const float z = sqrtf(fmaxf(0.0f, 1.0f - x * x - y * y));
    float3 tangent;
    float3 bitangent;
    make_basis(normal, tangent, bitangent);
    return normalize3(add(add(mul(tangent, x), mul(bitangent, y)), mul(normal, z)));
}

static __forceinline__ __device__ bool visible(float3 origin, float3 direction, float distance) {
    unsigned int blocked = 0;
    optixTrace(
        params.traversable,
        origin,
        direction,
        0.001f,
        distance - 0.002f,
        0.0f,
        OptixVisibilityMask(1),
        OPTIX_RAY_FLAG_TERMINATE_ON_FIRST_HIT | OPTIX_RAY_FLAG_DISABLE_ANYHIT,
        1,
        RAY_TYPE_COUNT,
        1,
        blocked
    );
    return blocked == 0;
}

static __forceinline__ __device__ float3 direct_lighting(float3 point, float3 normal, unsigned int& seed) {
    const float sample_u = random_float(seed);
    const float sample_v = random_float(seed);
    const AreaLight light = params.key_light;
    const float3 light_point = add(light.corner, add(mul(light.edge_u, sample_u), mul(light.edge_v, sample_v)));
    const float3 to_light = sub(light_point, point);
    const float distance_squared = fmaxf(dot3(to_light, to_light), 1.0e-6f);
    const float distance = sqrtf(distance_squared);
    const float3 direction = mul(to_light, 1.0f / distance);
    const float surface_cosine = fmaxf(0.0f, dot3(normal, direction));
    const float light_cosine = fmaxf(0.0f, -dot3(light.normal, direction));
    float3 result = make_float3(0.0f, 0.0f, 0.0f);
    if (surface_cosine > 0.0f && light_cosine > 0.0f && visible(add(point, mul(normal, 0.001f)), direction, distance)) {
        const float area = sqrtf(dot3(cross3(light.edge_u, light.edge_v), cross3(light.edge_u, light.edge_v)));
        result = mul(light.emission, surface_cosine * light_cosine * area / (3.14159265359f * distance_squared));
    }

    if (params.wrist_on) {
        const float3 wrist_delta = sub(params.wrist_position, point);
        const float wrist_distance_squared = fmaxf(dot3(wrist_delta, wrist_delta), 1.0e-6f);
        const float wrist_distance = sqrtf(wrist_distance_squared);
        const float3 wrist_direction = mul(wrist_delta, 1.0f / wrist_distance);
        const float wrist_cosine = fmaxf(0.0f, dot3(normal, wrist_direction));
        if (wrist_cosine > 0.0f && visible(add(point, mul(normal, 0.001f)), wrist_direction, wrist_distance)) {
            result = add(result, mul(params.wrist_emission, wrist_cosine / wrist_distance_squared));
        }
    }
    return result;
}

extern "C" __global__ void __raygen__render() {
    const uint3 index = optixGetLaunchIndex();
    const unsigned int pixel = index.y * params.width + index.x;
    unsigned int seed = tea(pixel, params.frame_index);
    float3 accumulated = make_float3(0.0f, 0.0f, 0.0f);
    float3 guide_albedo = make_float3(0.0f, 0.0f, 0.0f);
    float3 guide_normal = make_float3(0.0f, 0.0f, 0.0f);

    for (unsigned int sample = 0; sample < params.samples; ++sample) {
        const float2 screen = make_float2(
            (static_cast<float>(index.x) + random_float(seed)) / static_cast<float>(params.width) * 2.0f - 1.0f,
            (static_cast<float>(index.y) + random_float(seed)) / static_cast<float>(params.height) * 2.0f - 1.0f
        );
        float3 origin = params.eye;
        float3 direction = normalize3(add(params.camera_w, add(mul(params.camera_u, screen.x), mul(params.camera_v, screen.y))));
        float3 throughput = make_float3(1.0f, 1.0f, 1.0f);
        float3 sample_radiance = make_float3(0.0f, 0.0f, 0.0f);

        for (unsigned int depth = 0; depth < params.max_depth; ++depth) {
            RadiancePayload payload{};
            payload.attenuation = throughput;
            payload.seed = seed;
            payload.depth = depth;
            payload.done = false;
            unsigned int high;
            unsigned int low;
            pack_pointer(&payload, high, low);
            optixTrace(
                params.traversable,
                origin,
                direction,
                0.001f,
                1.0e16f,
                0.0f,
                OptixVisibilityMask(1),
                OPTIX_RAY_FLAG_DISABLE_ANYHIT,
                0,
                RAY_TYPE_COUNT,
                0,
                high,
                low
            );
            seed = payload.seed;
            sample_radiance = add(sample_radiance, payload.radiance);
            if (depth == 0) {
                guide_albedo = add(guide_albedo, payload.first_albedo);
                guide_normal = add(guide_normal, payload.first_normal);
            }
            if (payload.done) {
                break;
            }
            throughput = payload.attenuation;
            origin = payload.next_origin;
            direction = payload.next_direction;
        }
        accumulated = add(accumulated, sample_radiance);
    }

    const float inverse_samples = 1.0f / static_cast<float>(params.samples);
    const float3 color = mul(accumulated, inverse_samples);
    const float3 albedo = mul(guide_albedo, inverse_samples);
    const float3 normal = normalize3(mul(guide_normal, inverse_samples));
    params.color[pixel] = make_float4(color.x, color.y, color.z, 1.0f);
    params.albedo[pixel] = make_float4(albedo.x, albedo.y, albedo.z, 1.0f);
    params.normal[pixel] = make_float4(normal.x, normal.y, normal.z, 1.0f);
}

extern "C" __global__ void __miss__radiance() {
    RadiancePayload* payload = radiance_payload();
    const float3 direction = optixGetWorldRayDirection();
    const float gradient = 0.5f * (direction.z + 1.0f);
    const float3 environment = add(mul(params.environment_bottom, 1.0f - gradient),
                                   mul(params.environment_top, gradient));
    payload->radiance = mul(payload->attenuation, environment);
    payload->done = true;
}

extern "C" __global__ void __miss__shadow() {
    optixSetPayload_0(0u);
}

extern "C" __global__ void __closesthit__shadow() {
    optixSetPayload_0(1u);
}

extern "C" __global__ void __closesthit__radiance() {
    RadiancePayload* payload = radiance_payload();
    const HitGroupData* data = reinterpret_cast<const HitGroupData*>(optixGetSbtDataPointer());
    const unsigned int primitive = optixGetPrimitiveIndex();
    const float3 v0 = data->vertices[primitive * 3 + 0];
    const float3 v1 = data->vertices[primitive * 3 + 1];
    const float3 v2 = data->vertices[primitive * 3 + 2];
    float3 normal = normalize3(optixTransformNormalFromObjectToWorldSpace(cross3(sub(v1, v0), sub(v2, v0))));
    const float3 ray_direction = optixGetWorldRayDirection();
    if (dot3(normal, ray_direction) > 0.0f) {
        normal = mul(normal, -1.0f);
    }
    const float3 point = add(optixGetWorldRayOrigin(), mul(ray_direction, optixGetRayTmax()));
    // 纹理采样（#955）：重心插值 UV → tex2D（归一化读数 [0,1]，sRGB 样本）→ 唯一
    // srgb_to_linear 转线性后与 diffuse 相乘；无纹理保持纯 diffuse Lambertian 路径。
    // UV/纹理只改 albedo——不新增 alpha cutout、normal map、metalness 或 BRDF 分支。
    float3 albedo = data->diffuse;
    if (data->has_texture != 0u) {
        const float2 bary = optixGetTriangleBarycentrics();
        const float2 uv0 = data->texcoords[primitive * 3 + 0];
        const float2 uv1 = data->texcoords[primitive * 3 + 1];
        const float2 uv2 = data->texcoords[primitive * 3 + 2];
        const float w0 = 1.0f - bary.x - bary.y;
        const float2 uv = make_float2(
            w0 * uv0.x + bary.x * uv1.x + bary.y * uv2.x,
            w0 * uv0.y + bary.x * uv1.y + bary.y * uv2.y
        );
        const float4 sample_rgba = tex2D<float4>(data->texture, uv.x, uv.y);
        albedo = mul(albedo, srgb_to_linear(make_float3(sample_rgba.x, sample_rgba.y, sample_rgba.z)));
    }
    const float3 direct = direct_lighting(point, normal, payload->seed);
    // primary guide albedo 写最终采样后的线性 albedo（denoiser guide 与 beauty 一致）
    payload->radiance = mul(payload->attenuation, mul(albedo, direct));
    payload->attenuation = mul(payload->attenuation, albedo);
    payload->next_origin = add(point, mul(normal, 0.001f));
    payload->next_direction = cosine_hemisphere(normal, payload->seed);
    payload->first_albedo = albedo;
    payload->first_normal = normal;
    payload->done = false;
}
