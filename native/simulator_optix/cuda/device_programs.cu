// 路径追踪设备程序（#924：#914 P0 内核迁移，4 反弹契约不变；#959：glTF
// metallic-roughness PBR + 面积光 NEE×BSDF MIS + depth≥2 Russian roulette）。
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
    float bsdf_pdf;  // 生成 next_direction 的混合 PDF（miss 侧光源命中 MIS 用）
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
    tangent = normalize3(fabsf(normal.z) > 0.5f ? cross3(normal, make_float3(0.0f, 1.0f, 0.0f))
                                                 : cross3(make_float3(0.0f, 0.0f, 1.0f), normal));
    bitangent = cross3(normal, tangent);
}

static __forceinline__ __device__ void make_uv_basis(
    const HitGroupData* data,
    unsigned int primitive,
    float3 normal,
    float3& tangent,
    float3& bitangent
) {
    const float3 p0 = data->vertices[primitive * 3 + 0];
    const float3 p1 = data->vertices[primitive * 3 + 1];
    const float3 p2 = data->vertices[primitive * 3 + 2];
    const float2 uv0 = data->texcoords[primitive * 3 + 0];
    const float2 uv1 = data->texcoords[primitive * 3 + 1];
    const float2 uv2 = data->texcoords[primitive * 3 + 2];
    const float3 e1 = optixTransformVectorFromObjectToWorldSpace(sub(p1, p0));
    const float3 e2 = optixTransformVectorFromObjectToWorldSpace(sub(p2, p0));
    const float du1 = uv1.x - uv0.x;
    const float dv1 = uv1.y - uv0.y;
    const float du2 = uv2.x - uv0.x;
    const float dv2 = uv2.y - uv0.y;
    const float determinant = du1 * dv2 - du2 * dv1;
    if (fabsf(determinant) < 1.0e-8f) {
        make_basis(normal, tangent, bitangent);
        return;
    }
    const float inverse = 1.0f / determinant;
    tangent = normalize3(mul(sub(mul(e1, dv2), mul(e2, dv1)), inverse));
    bitangent = normalize3(mul(sub(mul(e2, du1), mul(e1, du2)), inverse));
    // Back-face hits flip the shading normal; preserve a right-handed basis.
    if (dot3(cross3(tangent, bitangent), normal) < 0.0f) {
        bitangent = mul(bitangent, -1.0f);
    }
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

// ---- glTF metallic-roughness BRDF（#959 / ADR 0026）----
// 真相源 = glTF 2.0 spec Appendix B（GGX + height-correlated Smith + Fresnel-Schlick
// + 能量守恒 diffuse 混合 + KHR_clearcoat 第二 lobe）；性质 oracle（Furnace 能量守恒
// 等）在 native 闸经渲染对拍。退化契约（#948 防线）：(metalness=0, roughness=1,
// clearcoat=0) 时求值 ≡ albedo/π、采样 ≡ 余弦半球——固定色/六色材质直照路径与
// PBR 前逐值一致。

constexpr float kPi = 3.14159265359f;

struct BrdfMaterial {
    float3 albedo;  // 线性反照率（纹理调制后）
    float metalness;
    float roughness;
    float clearcoat;
    float clearcoat_roughness;
};

static __forceinline__ __device__ bool brdf_is_lambertian(const BrdfMaterial& m) {
    return m.metalness == 0.0f && m.roughness >= 1.0f && m.clearcoat == 0.0f;
}

static __forceinline__ __device__ float pow5(float x) {
    const float x2 = x * x;
    return x2 * x2 * x;
}

static __forceinline__ __device__ float luminance(float3 c) {
    return 0.2126f * c.x + 0.7152f * c.y + 0.0722f * c.z;
}

// α = roughness²，下限防数值奇异（roughness→0 的狄拉克退化；测试 oracle 同口径）
static __forceinline__ __device__ float brdf_alpha(float roughness) {
    return fmaxf(roughness * roughness, 1.0e-3f);
}

static __forceinline__ __device__ float3 fresnel_schlick(float cos_theta, float3 f0) {
    const float3 one = make_float3(1.0f, 1.0f, 1.0f);
    return add(f0, mul(sub(one, f0), pow5(1.0f - fminf(fmaxf(cos_theta, 0.0f), 1.0f))));
}

static __forceinline__ __device__ float ggx_ndf(float n_dot_h, float alpha) {
    const float a2 = alpha * alpha;
    const float denom = n_dot_h * n_dot_h * (a2 - 1.0f) + 1.0f;
    return a2 / fmaxf(kPi * denom * denom, 1.0e-20f);
}

// Smith Λ(ω) = (−1 + √(1 + α²(1−c²)/c²))/2 的稳定形态（c = n·ω > 0）
static __forceinline__ __device__ float smith_lambda(float n_dot_w, float alpha) {
    const float a2 = alpha * alpha;
    const float c2 = n_dot_w * n_dot_w;
    const float s = sqrtf(fmaxf(c2 + a2 * (1.0f - c2), 0.0f));
    return 0.5f * (s / fmaxf(n_dot_w, 1.0e-7f) - 1.0f);
}

// height-correlated Smith 可见性 V = G2/(4·n·l·n·v)，G2 = 1/(1+Λ(l)+Λ(v))
static __forceinline__ __device__ float smith_visibility(float n_dot_v, float n_dot_l, float alpha) {
    const float g2 = 1.0f / (1.0f + smith_lambda(n_dot_v, alpha) + smith_lambda(n_dot_l, alpha));
    return g2 / fmaxf(4.0f * n_dot_v * n_dot_l, 1.0e-7f);
}

// KHR_clearcoat 的 Kelemen 可见性：V = 0.25/(v·h)²
static __forceinline__ __device__ float kelemen_visibility(float v_dot_h) {
    return 0.25f / fmaxf(v_dot_h * v_dot_h, 1.0e-7f);
}

static __forceinline__ __device__ float3 brdf_f0(const BrdfMaterial& m) {
    return add(mul(make_float3(0.04f, 0.04f, 0.04f), 1.0f - m.metalness), mul(m.albedo, m.metalness));
}

// lobe 选择概率（采样与 PDF 必须同源）：clearcoat 份额 = 0.5·cc；基础层内按 F0
// 亮度分镜面/漫反射（绝缘体 ~0.04，金属随 albedo）
static __forceinline__ __device__ void brdf_lobe_weights(const BrdfMaterial& m, float& w_cc, float& w_spec, float& w_diff) {
    w_cc = fminf(0.5f * m.clearcoat, 0.5f);
    const float rest = 1.0f - w_cc;
    const float p_spec = fminf(fmaxf(luminance(brdf_f0(m)), 0.04f), 0.9f);
    w_spec = rest * p_spec;
    w_diff = rest * (1.0f - p_spec);
}

// VNDF（可见法线分布）反射方向的 PDF：pdf(wi) = G1(v)·D(h)/(4·n·v)
static __forceinline__ __device__ float ggx_vndf_pdf(float n_dot_v, float n_dot_h, float alpha) {
    const float g1 = 1.0f / (1.0f + smith_lambda(n_dot_v, alpha));
    return g1 * ggx_ndf(n_dot_h, alpha) / fmaxf(4.0f * n_dot_v, 1.0e-7f);
}

// f = clearcoat·F_cc·D_cc·V_cc + (1 − clearcoat·F_cc)·base；base = (1−F)·(1−m)·albedo/π + F·D·V。
// 求值与混合 PDF 融合（同一方向的 h/Fresnel/NDF/Λ/lobe 权重只算一遍——NEE 与
// 弹射延续共用本函数，pdf 出参即 MIS 的 pdf_bsdf）
static __forceinline__ __device__ float3 brdf_eval_pdf(const BrdfMaterial& m, float3 n, float3 v, float3 wi, float& pdf) {
    const float n_dot_l = dot3(n, wi);
    const float n_dot_v = dot3(n, v);
    if (n_dot_l <= 0.0f || n_dot_v <= 0.0f) {
        pdf = 0.0f;
        return make_float3(0.0f, 0.0f, 0.0f);
    }
    if (brdf_is_lambertian(m)) {
        pdf = n_dot_l / kPi;
        return mul(m.albedo, 1.0f / kPi);
    }
    float w_cc;
    float w_spec;
    float w_diff;
    brdf_lobe_weights(m, w_cc, w_spec, w_diff);
    pdf = w_diff * n_dot_l / kPi;
    const float alpha = brdf_alpha(m.roughness);
    // 镜面瓣（基础 GGX + clearcoat）：h 退化（v≈−wi）或反射不成对（v·h≤0）时无定义
    const float3 hv = add(v, wi);
    float3 f = make_float3(0.0f, 0.0f, 0.0f);
    float n_dot_h = 0.0f;
    float v_dot_h = 0.0f;
    const float h2 = dot3(hv, hv);
    const bool specular_live = h2 >= 1.0e-12f && dot3(v, mul(hv, rsqrtf(h2))) > 0.0f;
    if (specular_live) {
        const float3 h = mul(hv, rsqrtf(h2));
        n_dot_h = fmaxf(dot3(n, h), 0.0f);
        v_dot_h = fmaxf(dot3(v, h), 0.0f);
        f = fresnel_schlick(v_dot_h, brdf_f0(m));
        if (w_spec > 0.0f) {
            pdf += w_spec * ggx_vndf_pdf(n_dot_v, n_dot_h, alpha);
        }
        if (w_cc > 0.0f) {
            pdf += w_cc * ggx_vndf_pdf(n_dot_v, n_dot_h, brdf_alpha(m.clearcoat_roughness));
        }
    }
    const float3 one = make_float3(1.0f, 1.0f, 1.0f);
    float3 base = mul(sub(one, f), mul(mul(m.albedo, 1.0f - m.metalness), 1.0f / kPi));
    if (specular_live) {
        base = add(base, mul(f, ggx_ndf(n_dot_h, alpha) * smith_visibility(n_dot_v, n_dot_l, alpha)));
        if (m.clearcoat > 0.0f) {
            const float f_cc = 0.04f + 0.96f * pow5(1.0f - v_dot_h);
            const float cc = m.clearcoat * f_cc * ggx_ndf(n_dot_h, brdf_alpha(m.clearcoat_roughness)) * kelemen_visibility(v_dot_h);
            base = add(mul(base, 1.0f - m.clearcoat * f_cc), make_float3(cc, cc, cc));
        }
    }
    return base;
}

// GGX VNDF 采样（Heitz 2018，局部系 n=+Z）：拉伸→圆盘采样→逆拉伸
static __forceinline__ __device__ float3 sample_ggx_vndf_local(float3 v_local, float alpha, float r1, float r2) {
    const float3 vh = normalize3(make_float3(alpha * v_local.x, alpha * v_local.y, v_local.z));
    const float lensq = vh.x * vh.x + vh.y * vh.y;
    const float3 t1 = lensq > 0.0f ? mul(make_float3(-vh.y, vh.x, 0.0f), rsqrtf(lensq)) : make_float3(1.0f, 0.0f, 0.0f);
    const float3 t2 = cross3(vh, t1);
    const float r = sqrtf(r1);
    const float phi = 2.0f * kPi * r2;
    const float p1 = r * cosf(phi);
    float p2 = r * sinf(phi);
    const float s = 0.5f * (1.0f + vh.z);
    p2 = (1.0f - s) * sqrtf(fmaxf(0.0f, 1.0f - p1 * p1)) + s * p2;
    const float p3 = sqrtf(fmaxf(0.0f, 1.0f - p1 * p1 - p2 * p2));
    const float3 nh = add(add(mul(t1, p1), mul(t2, p2)), mul(vh, p3));
    return normalize3(make_float3(alpha * nh.x, alpha * nh.y, fmaxf(nh.z, 0.0f)));
}

// 世界系 GGX 镜面方向：h ← VNDF 采样，wi = reflect(−v, h)
static __forceinline__ __device__ float3 sample_ggx(float3 n, float3 v, float alpha, unsigned int& seed) {
    float3 tangent;
    float3 bitangent;
    make_basis(n, tangent, bitangent);
    const float3 v_local = make_float3(dot3(v, tangent), dot3(v, bitangent), dot3(v, n));
    const float3 h_local = sample_ggx_vndf_local(v_local, alpha, random_float(seed), random_float(seed));
    const float3 h = normalize3(add(add(mul(tangent, h_local.x), mul(bitangent, h_local.y)), mul(n, h_local.z)));
    return normalize3(sub(mul(h, 2.0f * dot3(v, h)), v));
}

// BRDF 重要性采样：返回 wi 并带出该方向的求值与混合 PDF（Lambertian 退化组 ≡ 余弦半球）
static __forceinline__ __device__ float3 brdf_sample(const BrdfMaterial& m, float3 n, float3 v, unsigned int& seed,
                                                     float3& eval, float& pdf) {
    float3 wi;
    if (brdf_is_lambertian(m)) {
        wi = cosine_hemisphere(n, seed);
    } else {
        float w_cc;
        float w_spec;
        float w_diff;
        brdf_lobe_weights(m, w_cc, w_spec, w_diff);
        const float u = random_float(seed);
        if (u < w_cc) {
            wi = sample_ggx(n, v, brdf_alpha(m.clearcoat_roughness), seed);
        } else if (u < w_cc + w_spec) {
            wi = sample_ggx(n, v, brdf_alpha(m.roughness), seed);
        } else {
            wi = cosine_hemisphere(n, seed);
        }
    }
    eval = brdf_eval_pdf(m, n, v, wi, pdf);
    return wi;
}

// MIS power heuristic（β=2）
static __forceinline__ __device__ float power_heuristic(float pdf_a, float pdf_b) {
    const float a2 = pdf_a * pdf_a;
    return a2 / fmaxf(a2 + pdf_b * pdf_b, 1.0e-20f);
}

static __forceinline__ __device__ float area_light_area(const AreaLight& light) {
    const float3 cross = cross3(light.edge_u, light.edge_v);
    return sqrtf(dot3(cross, cross));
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

// 直接光（#959：面积光 NEE × MIS；腕部点光纯 NEE——点光 PDF 为 delta，不参与 MIS）。
// 腕部光 emission 沿用 P0 标定口径（历史上不含 1/π），为保持标定不漂移，贡献 =
// emission·(π·eval)·cos/d²——Lambertian 退化下与 #959 前逐值一致（#948 防线）。
static __forceinline__ __device__ float3 direct_lighting(const BrdfMaterial& m, float3 point, float3 normal, float3 wo,
                                                         unsigned int& seed, bool enable_mis) {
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
        const float area = area_light_area(light);
        const float pdf_light = distance_squared / fmaxf(area * light_cosine, 1.0e-12f);  // 立体角 PDF
        float pdf_bsdf = 0.0f;
        const float3 eval = brdf_eval_pdf(m, normal, wo, direction, pdf_bsdf);
        const float w = enable_mis ? power_heuristic(pdf_light, pdf_bsdf) : 1.0f;
        result = mul(mul(light.emission, eval), surface_cosine * w / pdf_light);
    }

    if (params.wrist_on) {
        const float3 wrist_delta = sub(params.wrist_position, point);
        const float wrist_distance_squared = fmaxf(dot3(wrist_delta, wrist_delta), 1.0e-6f);
        const float wrist_distance = sqrtf(wrist_distance_squared);
        const float3 wrist_direction = mul(wrist_delta, 1.0f / wrist_distance);
        const float wrist_cosine = fmaxf(0.0f, dot3(normal, wrist_direction));
        if (wrist_cosine > 0.0f && visible(add(point, mul(normal, 0.001f)), wrist_direction, wrist_distance)) {
            float wrist_pdf = 0.0f;  // 点光 delta PDF 不参与 MIS，pdf 出参弃用
            result = add(result, mul(mul(params.wrist_emission, brdf_eval_pdf(m, normal, wo, wrist_direction, wrist_pdf)),
                                     kPi * wrist_cosine / wrist_distance_squared));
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
        float bsdf_pdf = 0.0f;  // 生成当前 ray 的混合 PDF（逐弹接力进 payload，供 miss 侧 MIS）

        for (unsigned int depth = 0; depth < params.max_depth; ++depth) {
            RadiancePayload payload{};
            payload.attenuation = throughput;
            payload.bsdf_pdf = bsdf_pdf;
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
            bsdf_pdf = payload.bsdf_pdf;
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
    // BSDF 采样 ray 的面积光命中（#959 MIS 光源侧）：面积光非场景几何，命中它的
    // ray 必 miss 场景（光源悬于场景上方，无遮挡分支）——解析 ray-rect 求交计入
    // emission × power_heuristic(pdf_bsdf, pdf_light)。相机 ray（depth 0）不参与：
    // 保持光源对相机不可见（与 #959 前画面一致）。emission 全零 = 光源关闭：
    // 不遮挡环境光（否则零发射矩形会在天空挖洞）。
    if (payload->depth > 0 && payload->bsdf_pdf > 0.0f && luminance(params.key_light.emission) > 0.0f) {
        const float denom = dot3(params.key_light.normal, direction);
        if (denom < 0.0f) {  // 射向光源正面
            const float3 origin = optixGetWorldRayOrigin();
            const float t = dot3(sub(params.key_light.corner, origin), params.key_light.normal) / denom;
            if (t > 0.0f) {
                const float3 local = sub(add(origin, mul(direction, t)), params.key_light.corner);
                const float u = dot3(local, params.key_light.edge_u) / dot3(params.key_light.edge_u, params.key_light.edge_u);
                const float v = dot3(local, params.key_light.edge_v) / dot3(params.key_light.edge_v, params.key_light.edge_v);
                if (u >= 0.0f && u <= 1.0f && v >= 0.0f && v <= 1.0f) {
                    const float area = area_light_area(params.key_light);
                    const float pdf_light = t * t / fmaxf(area * (-denom), 1.0e-12f);
                    payload->radiance = mul(payload->attenuation,
                                            mul(params.key_light.emission, power_heuristic(payload->bsdf_pdf, pdf_light)));
                    payload->done = true;
                    return;
                }
            }
        }
    }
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
    float2 uv = make_float2(0.0f, 0.0f);
    if (data->has_texture != 0u || data->has_roughness_texture != 0u || data->has_normal_texture != 0u) {
        const float2 bary = optixGetTriangleBarycentrics();
        const float2 uv0 = data->texcoords[primitive * 3 + 0];
        const float2 uv1 = data->texcoords[primitive * 3 + 1];
        const float2 uv2 = data->texcoords[primitive * 3 + 2];
        const float w0 = 1.0f - bary.x - bary.y;
        uv = make_float2(
            w0 * uv0.x + bary.x * uv1.x + bary.y * uv2.x,
            w0 * uv0.y + bary.x * uv1.y + bary.y * uv2.y
        );
        uv.x *= data->repeat_u;
        uv.y *= data->repeat_v;
    }
    float3 albedo = data->diffuse;
    if (data->has_texture != 0u) {
        const float4 sample_rgba = tex2D<float4>(data->texture, uv.x, uv.y);
        albedo = mul(albedo, srgb_to_linear(make_float3(sample_rgba.x, sample_rgba.y, sample_rgba.z)));
    }
    if (data->has_normal_texture != 0u) {
        const float4 sample_rgba = tex2D<float4>(data->normal_texture, uv.x, uv.y);
        const float3 tangent_normal = normalize3(make_float3(
            sample_rgba.x * 2.0f - 1.0f,
            sample_rgba.y * 2.0f - 1.0f,
            sample_rgba.z * 2.0f - 1.0f
        ));
        float3 tangent;
        float3 bitangent;
        make_uv_basis(data, primitive, normal, tangent, bitangent);
        normal = normalize3(add(add(mul(tangent, tangent_normal.x), mul(bitangent, tangent_normal.y)),
                                mul(normal, tangent_normal.z)));
    }
    BrdfMaterial material{albedo, data->metalness, data->roughness, data->clearcoat, data->clearcoat_roughness};
    if (data->has_roughness_texture != 0u) {
        const float4 sample_rgba = tex2D<float4>(data->roughness_texture, uv.x, uv.y);
        material.roughness = fminf(fmaxf(material.roughness * sample_rgba.x, 0.0f), 1.0f);
    }
    const float3 wo = mul(ray_direction, -1.0f);
    const bool can_trace_next = payload->depth + 1 < params.max_depth;
    const float3 direct = direct_lighting(material, point, normal, wo, payload->seed, can_trace_next);
    // primary guide albedo 写最终采样后的线性 albedo（denoiser guide 与 beauty 一致）
    payload->radiance = mul(payload->attenuation, direct);
    payload->first_albedo = albedo;
    payload->first_normal = normal;
    if (!can_trace_next) {
        payload->done = true;
        return;
    }
    // 下一弹：BRDF 重要性采样（#959；Lambertian 退化组 ≡ 余弦半球，#948 防线）
    float pdf = 0.0f;
    float3 eval = make_float3(0.0f, 0.0f, 0.0f);
    const float3 wi = brdf_sample(material, normal, wo, payload->seed, eval, pdf);
    const float cos_wi = dot3(normal, wi);
    if (pdf <= 0.0f || cos_wi <= 0.0f) {
        payload->done = true;
        return;
    }
    float3 next = mul(payload->attenuation, mul(eval, cos_wi / pdf));
    // Russian roulette（#959）：depth≥2 按 throughput 亮度求生存，无偏化 4 弹截断
    if (payload->depth >= 2) {
        const float survival = fminf(fmaxf(luminance(next), 0.05f), 0.95f);
        if (random_float(payload->seed) > survival) {
            payload->done = true;
            return;
        }
        next = mul(next, 1.0f / survival);
    }
    payload->attenuation = next;
    payload->next_origin = add(point, mul(normal, 0.001f));
    payload->next_direction = wi;
    payload->bsdf_pdf = pdf;
    payload->done = false;
}
