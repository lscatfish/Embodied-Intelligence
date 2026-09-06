// 后处理设备代码（#924：#914 P0 迁移）。
// 固定链路：Neutral tone mapping（#908，与 WebGL/JS tone_map_math 同一曲线；
// #1414：通光量曝光增益乘在 Neutral 曲线前，与 JS 同语义）
// -> NIS 超分或直出（#1419：出图颗粒在两个最终内核内、输出分辨率、量化前
// 应用——与 WebGL finish.js 同语义：tone map 后线性域加性亮度噪声，逐像素
// 坐标哈希固定模式）；输出统一 BGR uchar（Python 侧零换通道复制）。

#include "postprocess.h"

#include <NIS_Config.h>

#include <algorithm>
#include <stdexcept>

namespace {

__constant__ NISConfig g_nis_config;
__constant__ float g_scale_coefficients[64][6];
__constant__ float g_usm_coefficients[64][6];

__device__ float saturate(float value) {
    return fminf(1.0f, fmaxf(0.0f, value));
}

__device__ float4 add4(float4 a, float4 b) {
    return make_float4(a.x + b.x, a.y + b.y, a.z + b.z, a.w + b.w);
}

__device__ float4 mul4(float4 value, float factor) {
    return make_float4(value.x * factor, value.y * factor, value.z * factor, value.w * factor);
}

__device__ float luminance(float4 color) {
    return 0.2126f * color.x + 0.7152f * color.y + 0.0722f * color.z;
}

__device__ float srgb_oetf(float value) {
    value = fmaxf(0.0f, value);
    return value <= 0.0031308f ? 12.92f * value : 1.055f * powf(value, 1.0f / 2.4f) - 0.055f;
}

__device__ float srgb_oetf_inv(float value) {
    value = fmaxf(0.0f, value);
    return value <= 0.04045f ? value / 12.92f : powf((value + 0.055f) / 1.055f, 2.4f);
}

// 出图颗粒（#1419）：逐像素确定性哈希——与 WebGL finish.js 同一公式
// （fract(sin(dot(fragCoord, (12.9898, 78.233))) · 43758.5453)，fragCoord 惯例
// 像素中心 +0.5），固定模式噪声：同坐标同值、帧间不闪，同世界状态重复出图
// 结果确定。两端浮点求值不逐位一致（GLSL/CUDA sin 实现差异），语义对齐口径 =
// 同分布同幅度（块方差统计对拍，非逐像素 diff）。
__device__ float grain_hash(unsigned int x, unsigned int y) {
    const float dot = fmaf(static_cast<float>(x) + 0.5f, 12.9898f, (static_cast<float>(y) + 0.5f) * 78.233f);
    const float value = sinf(dot) * 43758.5453f;
    return value - floorf(value);
}

// tone map 后线性域加性亮度噪声（与 WebGL finish.js 同语义同点）：sRGB 解码 →
// 线性域 += (hash-0.5)·2·grain（RGB 同量 = 亮度噪声，色度不动——传感器亮度噪声
// 为主，色彩颗粒观感脏）→ 重新编码。输入链上已是 sRGB 编码值（tone_map_kernel
// 的 srgb_oetf 在渲染分辨率应用），此处解码-加噪-编码即「线性域加噪」等价实现。
// grain == 0 时调用方整段跳过：oetf_inv∘oetf 浮点往返非逐位恒等，跳过才保
// 「grain=0 像素级不变」红线。
__device__ float3 apply_grain(float3 color, unsigned int x, unsigned int y, float grain) {
    const float noise = (grain_hash(x, y) - 0.5f) * 2.0f * grain;
    color.x = srgb_oetf(srgb_oetf_inv(color.x) + noise);
    color.y = srgb_oetf(srgb_oetf_inv(color.y) + noise);
    color.z = srgb_oetf(srgb_oetf_inv(color.z) + noise);
    return color;
}

__device__ float3 neutral_tone_map(float3 color, float exposure) {
    // 通光量（#1414）：线性域曝光增益乘在 Neutral 曲线前（与 WebGL/JS
    // tone_map_math 的 exposure 参数同语义；exposure=1.0 → ×1.0f 恒等直通，
    // 与现状逐位一致——回归红线）
    color.x = fminf(color.x * exposure, 10.0f);
    color.y = fminf(color.y * exposure, 10.0f);
    color.z = fminf(color.z * exposure, 10.0f);
    const float peak = fmaxf(color.x, fmaxf(color.y, color.z));
    const float offset = peak < 0.08f ? peak - 6.25f * peak * peak : 0.04f;
    color.x -= offset;
    color.y -= offset;
    color.z -= offset;
    const float shifted_peak = peak - offset;
    constexpr float start_compression = 0.76f;
    if (shifted_peak >= start_compression) {
        constexpr float distance = 1.0f - start_compression;
        const float new_peak = 1.0f - distance * distance / (shifted_peak + distance - start_compression);
        color.x *= new_peak / shifted_peak;
        color.y *= new_peak / shifted_peak;
        color.z *= new_peak / shifted_peak;
        const float desaturation = 1.0f - 1.0f / (0.15f * (shifted_peak - new_peak) + 1.0f);
        color.x += (new_peak - color.x) * desaturation;
        color.y += (new_peak - color.y) * desaturation;
        color.z += (new_peak - color.z) * desaturation;
    }
    return make_float3(saturate(color.x), saturate(color.y), saturate(color.z));
}

__global__ void tone_map_kernel(const float4* input, float4* output, unsigned int width, unsigned int height, float exposure) {
    const unsigned int x = blockIdx.x * blockDim.x + threadIdx.x;
    const unsigned int y = blockIdx.y * blockDim.y + threadIdx.y;
    if (x >= width || y >= height) {
        return;
    }
    const unsigned int index = y * width + x;
    const float4 source = input[index];
    const float3 mapped = neutral_tone_map(make_float3(source.x, source.y, source.z), exposure);
    output[index] = make_float4(srgb_oetf(mapped.x), srgb_oetf(mapped.y), srgb_oetf(mapped.z), 1.0f);
}

__device__ float4 sample_bilinear(const float4* input, unsigned int width, unsigned int height, float x, float y) {
    const float clamped_x = fminf(static_cast<float>(width - 1), fmaxf(0.0f, x));
    const float clamped_y = fminf(static_cast<float>(height - 1), fmaxf(0.0f, y));
    const int x0 = static_cast<int>(floorf(clamped_x));
    const int y0 = static_cast<int>(floorf(clamped_y));
    const int x1 = min(x0 + 1, static_cast<int>(width - 1));
    const int y1 = min(y0 + 1, static_cast<int>(height - 1));
    const float fx = clamped_x - static_cast<float>(x0);
    const float fy = clamped_y - static_cast<float>(y0);
    const float4 top = add4(mul4(input[y0 * width + x0], 1.0f - fx), mul4(input[y0 * width + x1], fx));
    const float4 bottom = add4(mul4(input[y1 * width + x0], 1.0f - fx), mul4(input[y1 * width + x1], fx));
    return add4(mul4(top, 1.0f - fy), mul4(bottom, fy));
}

__device__ float load_luma(const float4* input, unsigned int width, unsigned int height, int x, int y) {
    x = max(0, min(x, static_cast<int>(width) - 1));
    y = max(0, min(y, static_cast<int>(height) - 1));
    return luminance(input[y * width + x]);
}

__device__ float4 edge_map(const float values[6][6], int row, int column) {
    const float g0 = fabsf(values[row][column] + values[row][column + 1] + values[row][column + 2]
        - values[row + 2][column] - values[row + 2][column + 1] - values[row + 2][column + 2]);
    const float g45 = fabsf(values[row + 1][column] + values[row][column] + values[row][column + 1]
        - values[row + 2][column + 1] - values[row + 2][column + 2] - values[row + 1][column + 2]);
    const float g90 = fabsf(values[row][column] + values[row + 1][column] + values[row + 2][column]
        - values[row][column + 2] - values[row + 1][column + 2] - values[row + 2][column + 2]);
    const float g135 = fabsf(values[row + 1][column] + values[row + 2][column] + values[row + 2][column + 1]
        - values[row][column + 1] - values[row][column + 2] - values[row + 1][column + 2]);
    const float g0_90_max = fmaxf(g0, g90);
    const float g0_90_min = fminf(g0, g90);
    const float g45_135_max = fmaxf(g45, g135);
    const float g45_135_min = fminf(g45, g135);
    if (g0_90_max + g45_135_max == 0.0f) {
        return make_float4(0.0f, 0.0f, 0.0f, 0.0f);
    }
    const float e0_90 = fminf(g0_90_max / (g0_90_max + g45_135_max), 1.0f);
    const float e45_135 = 1.0f - e0_90;
    const bool c0_90 = g0_90_max > g0_90_min * g_nis_config.kDetectRatio
        && g0_90_max > g_nis_config.kDetectThres && g0_90_max > g45_135_min;
    const bool c45_135 = g45_135_max > g45_135_min * g_nis_config.kDetectRatio
        && g45_135_max > g_nis_config.kDetectThres && g45_135_max > g0_90_min;
    const float f0_90 = c0_90 && c45_135 ? e0_90 : 1.0f;
    const float f45_135 = c0_90 && c45_135 ? e45_135 : 1.0f;
    return make_float4(
        c0_90 && g0_90_max == g0 ? f0_90 : 0.0f,
        c0_90 && g0_90_max != g0 ? f0_90 : 0.0f,
        c45_135 && g45_135_max == g45 ? f45_135 : 0.0f,
        c45_135 && g45_135_max != g45 ? f45_135 : 0.0f
    );
}

__device__ float4 lerp4(float4 a, float4 b, float factor) {
    return add4(mul4(a, 1.0f - factor), mul4(b, factor));
}

__device__ float calc_lti(const float pixels[6], int phase) {
    float selected = phase <= 32 ? pixels[0] : pixels[3];
    const float a_min = fminf(fminf(pixels[1], pixels[2]), selected);
    const float a_max = fmaxf(fmaxf(pixels[1], pixels[2]), selected);
    selected = phase <= 32 ? pixels[2] : pixels[5];
    const float b_min = fminf(fminf(pixels[3], pixels[4]), selected);
    const float b_max = fmaxf(fmaxf(pixels[3], pixels[4]), selected);
    const float contrast_ratio = fmaxf(a_max - a_min, b_max - b_min)
        / (fminf(a_max - a_min, b_max - b_min) + g_nis_config.kEps);
    return (1.0f - saturate((contrast_ratio - g_nis_config.kMinContrastRatio) * g_nis_config.kRatioNorm))
        * g_nis_config.kContrastBoost;
}

__device__ float eval_poly6(const float pixels[6], int phase) {
    phase = max(0, min(63, phase));
    float scaled = 0.0f;
    float usm = 0.0f;
#pragma unroll
    for (int index = 0; index < 6; ++index) {
        scaled += g_scale_coefficients[phase][index] * pixels[index];
        usm += g_usm_coefficients[phase][index] * pixels[index];
    }
    const float scale = 1.0f - saturate((scaled - g_nis_config.kSharpStartY) * g_nis_config.kSharpScaleY);
    usm *= scale * g_nis_config.kSharpStrengthScale + g_nis_config.kSharpStrengthMin;
    const float limit = (scale * g_nis_config.kSharpLimitScale + g_nis_config.kSharpLimitMin) * scaled;
    usm = fminf(limit, fmaxf(-limit, usm));
    return scaled + usm * calc_lti(pixels, phase);
}

__device__ float filter_normal(const float pixels[6][6], int phase_x, int phase_y) {
    float result = 0.0f;
#pragma unroll
    for (int column = 0; column < 6; ++column) {
        float vertical = 0.0f;
#pragma unroll
        for (int row = 0; row < 6; ++row) {
            vertical += pixels[row][column] * g_scale_coefficients[phase_y][row];
        }
        result += vertical * g_scale_coefficients[phase_x][column];
    }
    return result;
}

__device__ float directional_filters(
    const float p[6][6], float fx, float fy, int phase_x, int phase_y, float4 weights
) {
    float result = 0.0f;
    if (weights.x > 0.0f) {
        float values[6];
#pragma unroll
        for (int index = 0; index < 6; ++index) values[index] = p[index][2] + (p[index][3] - p[index][2]) * fx;
        result += eval_poly6(values, phase_y) * weights.x;
    }
    if (weights.y > 0.0f) {
        float values[6];
#pragma unroll
        for (int index = 0; index < 6; ++index) values[index] = p[2][index] + (p[3][index] - p[2][index]) * fy;
        result += eval_poly6(values, phase_x) * weights.y;
    }
    if (weights.z > 0.0f) {
        float blend = 0.5f + 0.5f * (fx - fy);
        float temporary[7];
        temporary[1] = p[2][1] + (p[1][2] - p[2][1]) * blend;
        temporary[3] = p[3][2] + (p[2][3] - p[3][2]) * blend;
        temporary[5] = p[4][3] + (p[3][4] - p[4][3]) * blend;
        blend -= 0.5f;
        const float amount = fabsf(blend);
        temporary[0] = p[1][1] + ((blend >= 0.0f ? p[0][2] : p[2][0]) - p[1][1]) * amount;
        temporary[2] = p[2][2] + ((blend >= 0.0f ? p[1][3] : p[3][1]) - p[2][2]) * amount;
        temporary[4] = p[3][3] + ((blend >= 0.0f ? p[2][4] : p[4][2]) - p[3][3]) * amount;
        temporary[6] = p[4][4] + ((blend >= 0.0f ? p[3][5] : p[5][3]) - p[4][4]) * amount;
        float phase = fx + fy;
        const int offset = phase >= 1.0f ? 1 : 0;
        phase -= static_cast<float>(offset);
        float values[6];
#pragma unroll
        for (int index = 0; index < 6; ++index) values[index] = temporary[index + offset];
        result += eval_poly6(values, static_cast<int>(phase * 64.0f)) * weights.z;
    }
    if (weights.w > 0.0f) {
        float blend = 0.5f * (fx + fy);
        float temporary[7];
        temporary[1] = p[3][1] + (p[4][2] - p[3][1]) * blend;
        temporary[3] = p[2][2] + (p[3][3] - p[2][2]) * blend;
        temporary[5] = p[1][3] + (p[2][4] - p[1][3]) * blend;
        blend -= 0.5f;
        const float amount = fabsf(blend);
        temporary[0] = p[4][1] + ((blend >= 0.0f ? p[5][2] : p[3][0]) - p[4][1]) * amount;
        temporary[2] = p[3][2] + ((blend >= 0.0f ? p[4][3] : p[2][1]) - p[3][2]) * amount;
        temporary[4] = p[2][3] + ((blend >= 0.0f ? p[3][4] : p[1][2]) - p[2][3]) * amount;
        temporary[6] = p[1][4] + ((blend >= 0.0f ? p[2][5] : p[0][3]) - p[1][4]) * amount;
        float phase = 1.0f + fx - fy;
        const int offset = phase >= 1.0f ? 1 : 0;
        phase -= static_cast<float>(offset);
        float values[6];
#pragma unroll
        for (int index = 0; index < 6; ++index) values[index] = temporary[index + offset];
        result += eval_poly6(values, static_cast<int>(phase * 64.0f)) * weights.w;
    }
    return result;
}

__global__ void nis_kernel(
    const float4* input,
    uchar3* output,
    unsigned int input_width,
    unsigned int input_height,
    unsigned int output_width,
    unsigned int output_height,
    float grain
) {
    const unsigned int x = blockIdx.x * blockDim.x + threadIdx.x;
    const unsigned int y = blockIdx.y * blockDim.y + threadIdx.y;
    if (x >= output_width || y >= output_height) return;

    const float source_x = (static_cast<float>(x) + 0.5f) * g_nis_config.kScaleX - 0.5f;
    const float source_y = (static_cast<float>(y) + 0.5f) * g_nis_config.kScaleY - 0.5f;
    const int base_x = static_cast<int>(floorf(source_x));
    const int base_y = static_cast<int>(floorf(source_y));
    const float fx = source_x - floorf(source_x);
    const float fy = source_y - floorf(source_y);
    const int phase_x = min(63, static_cast<int>(fx * 64.0f));
    const int phase_y = min(63, static_cast<int>(fy * 64.0f));

    float pixels[6][6];
#pragma unroll
    for (int row = 0; row < 6; ++row) {
#pragma unroll
        for (int column = 0; column < 6; ++column) {
            pixels[row][column] = load_luma(input, input_width, input_height, base_x - 2 + column, base_y - 2 + row);
        }
    }
    const float4 edge00 = edge_map(pixels, 1, 1);
    const float4 edge01 = edge_map(pixels, 1, 2);
    const float4 edge10 = edge_map(pixels, 2, 1);
    const float4 edge11 = edge_map(pixels, 2, 2);
    const float4 weights = lerp4(lerp4(edge00, edge01, fx), lerp4(edge10, edge11, fx), fy);
    const float base_weight = 1.0f - weights.x - weights.y - weights.z - weights.w;
    const float filtered_luma = filter_normal(pixels, phase_x, phase_y) * base_weight
        + directional_filters(pixels, fx, fy, phase_x, phase_y, weights);
    float4 color = sample_bilinear(input, input_width, input_height, source_x, source_y);
    const float correction = filtered_luma - luminance(color);
    color.x = saturate(color.x + correction);
    color.y = saturate(color.y + correction);
    color.z = saturate(color.z + correction);
    // 出图颗粒（#1419）：输出分辨率、量化前加噪（grain=0 整段跳过保像素级不变红线）
    if (grain > 0.0f) {
        const float3 grained = apply_grain(make_float3(color.x, color.y, color.z), x, y, grain);
        color.x = grained.x;
        color.y = grained.y;
        color.z = grained.z;
    }
    // BGR 内存序（uchar3 x/y/z = 字节 0/1/2）
    output[y * output_width + x] = make_uchar3(
        static_cast<unsigned char>(color.z * 255.0f + 0.5f),
        static_cast<unsigned char>(color.y * 255.0f + 0.5f),
        static_cast<unsigned char>(color.x * 255.0f + 0.5f)
    );
}

__global__ void bgr_kernel(const float4* input, uchar3* output, unsigned int width, unsigned int height, float grain) {
    const unsigned int x = blockIdx.x * blockDim.x + threadIdx.x;
    const unsigned int y = blockIdx.y * blockDim.y + threadIdx.y;
    if (x >= width || y >= height) return;
    const float4 color = input[y * width + x];
    float3 encoded = make_float3(saturate(color.x), saturate(color.y), saturate(color.z));
    // 出图颗粒（#1419）：输出分辨率、量化前加噪（grain=0 整段跳过保像素级不变红线）
    if (grain > 0.0f) {
        encoded = apply_grain(encoded, x, y, grain);
    }
    // BGR 内存序（uchar3 x/y/z = 字节 0/1/2）
    output[y * width + x] = make_uchar3(
        static_cast<unsigned char>(encoded.z * 255.0f + 0.5f),
        static_cast<unsigned char>(encoded.y * 255.0f + 0.5f),
        static_cast<unsigned char>(encoded.x * 255.0f + 0.5f)
    );
}

void check_cuda(cudaError_t result, const char* operation) {
    if (result != cudaSuccess) {
        throw std::runtime_error(std::string(operation) + ": " + cudaGetErrorString(result));
    }
}

}  // 命名空间

void launch_neutral_tone_map(const float4* input, float4* output, unsigned int width, unsigned int height, cudaStream_t stream, float exposure) {
    const dim3 threads(16, 16);
    const dim3 blocks((width + 15) / 16, (height + 15) / 16);
    tone_map_kernel<<<blocks, threads, 0, stream>>>(input, output, width, height, exposure);
    check_cuda(cudaGetLastError(), "启动 Neutral tone mapping");
}

void launch_nis_scaler(
    const float4* input,
    uchar3* output,
    unsigned int input_width,
    unsigned int input_height,
    unsigned int output_width,
    unsigned int output_height,
    cudaStream_t stream,
    float grain
) {
    NISConfig config{};
    if (!NVScalerUpdateConfig(config, 0.0f, 0, 0, input_width, input_height, input_width, input_height,
                              0, 0, output_width, output_height, output_width, output_height, NISHDRMode::None)) {
        throw std::runtime_error("NIS rejected the requested scale ratio");
    }
    float scale_coefficients[64][6]{};
    float usm_coefficients[64][6]{};
    for (int phase = 0; phase < 64; ++phase) {
        for (int tap = 0; tap < 6; ++tap) {
            scale_coefficients[phase][tap] = coef_scale[phase][tap];
            usm_coefficients[phase][tap] = coef_usm[phase][tap];
        }
    }
    check_cuda(cudaMemcpyToSymbolAsync(g_nis_config, &config, sizeof(config), 0, cudaMemcpyHostToDevice, stream), "upload NIS config");
    check_cuda(cudaMemcpyToSymbolAsync(g_scale_coefficients, scale_coefficients, sizeof(scale_coefficients), 0, cudaMemcpyHostToDevice, stream), "upload NIS scaler coefficients");
    check_cuda(cudaMemcpyToSymbolAsync(g_usm_coefficients, usm_coefficients, sizeof(usm_coefficients), 0, cudaMemcpyHostToDevice, stream), "upload NIS USM coefficients");
    const dim3 threads(16, 16);
    const dim3 blocks((output_width + 15) / 16, (output_height + 15) / 16);
    nis_kernel<<<blocks, threads, 0, stream>>>(input, output, input_width, input_height, output_width, output_height, grain);
    check_cuda(cudaGetLastError(), "launch NIS scaler");
}

void launch_bgr_output(const float4* input, uchar3* output, unsigned int width, unsigned int height, cudaStream_t stream, float grain) {
    const dim3 threads(16, 16);
    const dim3 blocks((width + 15) / 16, (height + 15) / 16);
    bgr_kernel<<<blocks, threads, 0, stream>>>(input, output, width, height, grain);
    check_cuda(cudaGetLastError(), "launch BGR output");
}
