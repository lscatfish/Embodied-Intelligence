#pragma once

#include <cuda_runtime.h>

void launch_neutral_tone_map(const float4* input, float4* output, unsigned int width, unsigned int height, cudaStream_t stream, float exposure);
void launch_nis_scaler(
    const float4* input,
    uchar3* output,
    unsigned int input_width,
    unsigned int input_height,
    unsigned int output_width,
    unsigned int output_height,
    cudaStream_t stream,
    float grain
);
void launch_bgr_output(const float4* input, uchar3* output, unsigned int width, unsigned int height, cudaStream_t stream, float grain);
