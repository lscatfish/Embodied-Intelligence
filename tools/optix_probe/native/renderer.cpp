#include "renderer.h"

#include "device_programs_ptx.h"
#include "postprocess.h"
#include "shared.h"

#include <cuda.h>
#include <cuda_runtime.h>
#include <optix.h>
#include <optix_function_table_definition.h>
#include <optix_stack_size.h>
#include <optix_stubs.h>

#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstring>
#include <format>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace {

using Clock = std::chrono::steady_clock;

template <typename Data>
struct alignas(OPTIX_SBT_RECORD_ALIGNMENT) SbtRecord {
    char header[OPTIX_SBT_RECORD_HEADER_SIZE];
    Data data;
};

using RaygenRecord = SbtRecord<EmptyRecordData>;
using MissRecord = SbtRecord<EmptyRecordData>;
using HitRecord = SbtRecord<HitGroupData>;

void check_cuda(cudaError_t result, const char* operation) {
    if (result != cudaSuccess) {
        throw std::runtime_error(std::format("{}: {}", operation, cudaGetErrorString(result)));
    }
}

void check_driver(CUresult result, const char* operation) {
    if (result != CUDA_SUCCESS) {
        const char* name = nullptr;
        const char* description = nullptr;
        cuGetErrorName(result, &name);
        cuGetErrorString(result, &description);
        throw std::runtime_error(std::format("{}: {} ({})", operation, description ? description : "未知错误", name ? name : "未知"));
    }
}

void check_optix(OptixResult result, const char* operation) {
    if (result != OPTIX_SUCCESS) {
        throw std::runtime_error(std::format("{}: OptiX 错误 {}", operation, static_cast<int>(result)));
    }
}

double elapsed_ms(Clock::time_point start) {
    return std::chrono::duration<double, std::milli>(Clock::now() - start).count();
}

float3 add(float3 a, float3 b) {
    return make_float3(a.x + b.x, a.y + b.y, a.z + b.z);
}

float3 sub(float3 a, float3 b) {
    return make_float3(a.x - b.x, a.y - b.y, a.z - b.z);
}

float3 mul(float3 value, float factor) {
    return make_float3(value.x * factor, value.y * factor, value.z * factor);
}

float dot(float3 a, float3 b) {
    return a.x * b.x + a.y * b.y + a.z * b.z;
}

float3 cross(float3 a, float3 b) {
    return make_float3(a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x);
}

float3 normalize(float3 value) {
    return mul(value, 1.0f / std::sqrt(std::max(dot(value, value), 1.0e-20f)));
}

std::array<float, 12> transform(float sx, float sy, float sz, float tx, float ty, float tz) {
    return {sx, 0.0f, 0.0f, tx, 0.0f, sy, 0.0f, ty, 0.0f, 0.0f, sz, tz};
}

std::vector<float3> make_unit_cube() {
    const float3 p000 = make_float3(-0.5f, -0.5f, 0.0f);
    const float3 p100 = make_float3(0.5f, -0.5f, 0.0f);
    const float3 p110 = make_float3(0.5f, 0.5f, 0.0f);
    const float3 p010 = make_float3(-0.5f, 0.5f, 0.0f);
    const float3 p001 = make_float3(-0.5f, -0.5f, 1.0f);
    const float3 p101 = make_float3(0.5f, -0.5f, 1.0f);
    const float3 p111 = make_float3(0.5f, 0.5f, 1.0f);
    const float3 p011 = make_float3(-0.5f, 0.5f, 1.0f);
    return {
        p000, p110, p100, p000, p010, p110,
        p001, p101, p111, p001, p111, p011,
        p000, p100, p101, p000, p101, p001,
        p010, p011, p111, p010, p111, p110,
        p000, p001, p011, p000, p011, p010,
        p100, p110, p111, p100, p111, p101,
    };
}

std::vector<float3> make_unit_plane() {
    constexpr int subdivisions = 40;
    std::vector<float3> vertices;
    vertices.reserve(subdivisions * subdivisions * 6);
    for (int row = 0; row < subdivisions; ++row) {
        for (int column = 0; column < subdivisions; ++column) {
            const float x0 = -0.5f + static_cast<float>(column) / subdivisions;
            const float x1 = -0.5f + static_cast<float>(column + 1) / subdivisions;
            const float y0 = -0.5f + static_cast<float>(row) / subdivisions;
            const float y1 = -0.5f + static_cast<float>(row + 1) / subdivisions;
            vertices.insert(vertices.end(), {
                make_float3(x0, y0, 0.0f), make_float3(x1, y0, 0.0f), make_float3(x1, y1, 0.0f),
                make_float3(x0, y0, 0.0f), make_float3(x1, y1, 0.0f), make_float3(x0, y1, 0.0f),
            });
        }
    }
    return vertices;
}

void optix_log(unsigned int level, const char* tag, const char* message, void*) {
    if (level <= 2) {
        OutputDebugStringA(std::format("[OptiX][{}][{}] {}\n", level, tag, message).c_str());
    }
}

class GpuTimer {
public:
    GpuTimer() {
        check_cuda(cudaEventCreate(&start_), "创建 CUDA 起始事件");
        check_cuda(cudaEventCreate(&stop_), "创建 CUDA 结束事件");
    }

    ~GpuTimer() {
        cudaEventDestroy(start_);
        cudaEventDestroy(stop_);
    }

    void start(cudaStream_t stream) {
        check_cuda(cudaEventRecord(start_, stream), "记录 CUDA 起始事件");
    }

    float stop(cudaStream_t stream) {
        check_cuda(cudaEventRecord(stop_, stream), "记录 CUDA 结束事件");
        check_cuda(cudaEventSynchronize(stop_), "同步 CUDA 结束事件");
        float milliseconds = 0.0f;
        check_cuda(cudaEventElapsedTime(&milliseconds, start_, stop_), "计算 CUDA 事件耗时");
        return milliseconds;
    }

private:
    cudaEvent_t start_{};
    cudaEvent_t stop_{};
};

}  // 命名空间

class OptixProbeRenderer::Impl {
public:
    Impl(unsigned int width, unsigned int height, unsigned int output_width, unsigned int output_height, unsigned int samples)
        : width(width), height(height), output_width(output_width), output_height(output_height), samples(samples) {
        if (width == 0 || height == 0 || output_width == 0 || output_height == 0 || samples == 0) {
            throw std::invalid_argument("分辨率和采样数必须为正数");
        }
        try {
            initialize();
        } catch (...) {
            cleanup();
            throw;
        }
    }

    ~Impl() {
        cleanup();
    }

    struct Gas {
        CUdeviceptr vertices{};
        CUdeviceptr output{};
        OptixTraversableHandle handle{};
        unsigned int vertex_count{};
    };

    void initialize() {
        auto total_start = Clock::now();
        auto stage_start = Clock::now();
        check_driver(cuInit(0), "初始化 CUDA Driver");
        check_driver(cuDeviceGet(&device, 0), "获取 CUDA 设备");
        check_driver(cuCtxCreate(&cuda_context, 0, device), "显式创建 CUDA context");
        check_cuda(cudaStreamCreate(&stream), "创建 CUDA stream");
        cold["cuda_context"] = elapsed_ms(stage_start);

        stage_start = Clock::now();
        check_optix(optixInit(), "初始化 OptiX 函数表");
        OptixDeviceContextOptions context_options{};
        context_options.logCallbackFunction = optix_log;
        context_options.logCallbackLevel = 2;
        check_optix(optixDeviceContextCreate(cuda_context, &context_options, &optix_context), "创建 OptiX context");
        cold["optix_context"] = elapsed_ms(stage_start);

        stage_start = Clock::now();
        cube = build_gas(make_unit_cube());
        plane = build_gas(make_unit_plane());
        create_instances();
        build_ias(OPTIX_BUILD_OPERATION_BUILD);
        cold["accel"] = elapsed_ms(stage_start);

        stage_start = Clock::now();
        create_pipeline();
        create_sbt();
        cold["pipeline_sbt"] = elapsed_ms(stage_start);

        stage_start = Clock::now();
        allocate_frame_buffers();
        create_denoiser();
        cold["denoiser_buffers"] = elapsed_ms(stage_start);
        cold["total"] = elapsed_ms(total_start);
    }

    Gas build_gas(const std::vector<float3>& vertices) {
        Gas gas{};
        gas.vertex_count = static_cast<unsigned int>(vertices.size());
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&gas.vertices), vertices.size() * sizeof(float3)), "分配 GAS 顶点");
        check_cuda(cudaMemcpy(reinterpret_cast<void*>(gas.vertices), vertices.data(), vertices.size() * sizeof(float3), cudaMemcpyHostToDevice), "上传 GAS 顶点");
        const uint32_t flags = OPTIX_GEOMETRY_FLAG_DISABLE_ANYHIT;
        OptixBuildInput input{};
        input.type = OPTIX_BUILD_INPUT_TYPE_TRIANGLES;
        input.triangleArray.vertexFormat = OPTIX_VERTEX_FORMAT_FLOAT3;
        input.triangleArray.vertexStrideInBytes = sizeof(float3);
        input.triangleArray.numVertices = gas.vertex_count;
        input.triangleArray.vertexBuffers = &gas.vertices;
        input.triangleArray.flags = &flags;
        input.triangleArray.numSbtRecords = 1;
        OptixAccelBuildOptions options{};
        options.buildFlags = OPTIX_BUILD_FLAG_PREFER_FAST_TRACE;
        options.operation = OPTIX_BUILD_OPERATION_BUILD;
        OptixAccelBufferSizes sizes{};
        check_optix(optixAccelComputeMemoryUsage(optix_context, &options, &input, 1, &sizes), "计算 GAS 内存");
        CUdeviceptr temporary{};
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&temporary), sizes.tempSizeInBytes), "分配 GAS 临时内存");
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&gas.output), sizes.outputSizeInBytes), "分配 GAS 输出内存");
        check_optix(optixAccelBuild(optix_context, stream, &options, &input, 1, temporary, sizes.tempSizeInBytes,
                                    gas.output, sizes.outputSizeInBytes, &gas.handle, nullptr, 0), "构建 GAS");
        check_cuda(cudaStreamSynchronize(stream), "同步 GAS 构建");
        check_cuda(cudaFree(reinterpret_cast<void*>(temporary)), "释放 GAS 临时内存");
        return gas;
    }

    void create_instances() {
        instances.resize(12);
        set_instance(0, plane.handle, 0, transform(1.2f, 0.9f, 1.0f, 0.0f, 0.0f, 0.0f));
        set_instance(1, cube.handle, 1, transform(0.38f, 0.28f, 0.012f, 0.25f, 0.15f, 0.001f));
        set_instance(2, cube.handle, 1, transform(0.40f, 0.012f, 0.035f, 0.25f, 0.285f, 0.013f));
        set_instance(3, cube.handle, 1, transform(0.40f, 0.012f, 0.035f, 0.25f, 0.015f, 0.013f));
        set_instance(4, cube.handle, 1, transform(0.012f, 0.28f, 0.035f, 0.055f, 0.15f, 0.013f));
        set_instance(5, cube.handle, 2, transform(0.055f, 0.055f, 0.055f, -0.28f, -0.16f, 0.001f));
        set_instance(6, cube.handle, 3, transform(0.055f, 0.055f, 0.055f, -0.10f, -0.16f, 0.001f));
        set_instance(7, cube.handle, 4, transform(0.055f, 0.055f, 0.055f, 0.08f, -0.16f, 0.001f));
        set_instance(8, cube.handle, 1, transform(0.055f, 0.055f, 0.055f, -0.28f, 0.02f, 0.001f));
        set_instance(9, cube.handle, 6, transform(0.055f, 0.055f, 0.055f, -0.10f, 0.02f, 0.001f));
        set_instance(10, cube.handle, 7, transform(0.055f, 0.055f, 0.055f, 0.08f, 0.02f, 0.001f));
        set_instance(11, plane.handle, 5, transform(0.055f, 0.055f, 1.0f, -0.28f, 0.02f, 0.0561f));
    }

    void set_instance(std::size_t index, OptixTraversableHandle handle, unsigned int material, const std::array<float, 12>& matrix) {
        OptixInstance instance{};
        std::copy(matrix.begin(), matrix.end(), instance.transform);
        instance.instanceId = static_cast<unsigned int>(index);
        instance.sbtOffset = material * RAY_TYPE_COUNT;
        instance.visibilityMask = 255;
        instance.flags = OPTIX_INSTANCE_FLAG_NONE;
        instance.traversableHandle = handle;
        instances[index] = instance;
    }

    void build_ias(OptixBuildOperation operation) {
        const std::size_t instance_bytes = instances.size() * sizeof(OptixInstance);
        if (!d_instances) {
            check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_instances), instance_bytes), "分配 IAS instances");
        }
        check_cuda(cudaMemcpyAsync(reinterpret_cast<void*>(d_instances), instances.data(), instance_bytes, cudaMemcpyHostToDevice, stream), "上传 IAS instances");
        OptixBuildInput input{};
        input.type = OPTIX_BUILD_INPUT_TYPE_INSTANCES;
        input.instanceArray.instances = d_instances;
        input.instanceArray.numInstances = static_cast<unsigned int>(instances.size());
        OptixAccelBuildOptions options{};
        options.buildFlags = OPTIX_BUILD_FLAG_ALLOW_UPDATE | OPTIX_BUILD_FLAG_PREFER_FAST_TRACE;
        options.operation = operation;
        if (operation == OPTIX_BUILD_OPERATION_BUILD) {
            check_optix(optixAccelComputeMemoryUsage(optix_context, &options, &input, 1, &ias_sizes), "计算 IAS 内存");
            check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_ias_temp), std::max(ias_sizes.tempSizeInBytes, ias_sizes.tempUpdateSizeInBytes)), "分配 IAS 临时内存");
            check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_ias_output), ias_sizes.outputSizeInBytes), "分配 IAS 输出内存");
        }
        check_optix(optixAccelBuild(optix_context, stream, &options, &input, 1, d_ias_temp,
                                    operation == OPTIX_BUILD_OPERATION_BUILD ? ias_sizes.tempSizeInBytes : ias_sizes.tempUpdateSizeInBytes,
                                    d_ias_output, ias_sizes.outputSizeInBytes, &ias_handle, nullptr, 0), "构建或更新 IAS");
        check_cuda(cudaStreamSynchronize(stream), "同步 IAS 构建");
    }

    void create_pipeline() {
        OptixModuleCompileOptions module_options{};
        module_options.optLevel = OPTIX_COMPILE_OPTIMIZATION_LEVEL_3;
        module_options.debugLevel = OPTIX_COMPILE_DEBUG_LEVEL_NONE;
        pipeline_options.usesMotionBlur = false;
        pipeline_options.traversableGraphFlags = OPTIX_TRAVERSABLE_GRAPH_FLAG_ALLOW_SINGLE_LEVEL_INSTANCING;
        pipeline_options.numPayloadValues = 2;
        pipeline_options.numAttributeValues = 2;
        pipeline_options.exceptionFlags = OPTIX_EXCEPTION_FLAG_NONE;
        pipeline_options.pipelineLaunchParamsVariableName = "params";
        pipeline_options.usesPrimitiveTypeFlags = static_cast<unsigned int>(OPTIX_PRIMITIVE_TYPE_FLAGS_TRIANGLE);
        char log[8192]{};
        std::size_t log_size = sizeof(log);
        check_optix(optixModuleCreate(optix_context, &module_options, &pipeline_options, OPTIX_PROBE_PTX,
                                      std::strlen(OPTIX_PROBE_PTX), log, &log_size, &module), "创建 OptiX module");

        OptixProgramGroupOptions group_options{};
        OptixProgramGroupDesc raygen_desc{};
        raygen_desc.kind = OPTIX_PROGRAM_GROUP_KIND_RAYGEN;
        raygen_desc.raygen.module = module;
        raygen_desc.raygen.entryFunctionName = "__raygen__render";
        log_size = sizeof(log);
        check_optix(optixProgramGroupCreate(optix_context, &raygen_desc, 1, &group_options, log, &log_size, &raygen_group), "创建 raygen group");

        std::array<OptixProgramGroupDesc, 2> miss_desc{};
        miss_desc[0].kind = OPTIX_PROGRAM_GROUP_KIND_MISS;
        miss_desc[0].miss.module = module;
        miss_desc[0].miss.entryFunctionName = "__miss__radiance";
        miss_desc[1].kind = OPTIX_PROGRAM_GROUP_KIND_MISS;
        miss_desc[1].miss.module = module;
        miss_desc[1].miss.entryFunctionName = "__miss__shadow";
        log_size = sizeof(log);
        check_optix(optixProgramGroupCreate(optix_context, miss_desc.data(), 2, &group_options, log, &log_size, miss_groups.data()), "创建 miss groups");

        std::array<OptixProgramGroupDesc, 2> hit_desc{};
        hit_desc[0].kind = OPTIX_PROGRAM_GROUP_KIND_HITGROUP;
        hit_desc[0].hitgroup.moduleCH = module;
        hit_desc[0].hitgroup.entryFunctionNameCH = "__closesthit__radiance";
        hit_desc[1].kind = OPTIX_PROGRAM_GROUP_KIND_HITGROUP;
        hit_desc[1].hitgroup.moduleCH = module;
        hit_desc[1].hitgroup.entryFunctionNameCH = "__closesthit__shadow";
        log_size = sizeof(log);
        check_optix(optixProgramGroupCreate(optix_context, hit_desc.data(), 2, &group_options, log, &log_size, hit_groups.data()), "创建 hit groups");

        std::array<OptixProgramGroup, 5> groups{raygen_group, miss_groups[0], miss_groups[1], hit_groups[0], hit_groups[1]};
        OptixPipelineLinkOptions link_options{};
        link_options.maxTraceDepth = 2;
        log_size = sizeof(log);
        check_optix(optixPipelineCreate(optix_context, &pipeline_options, &link_options, groups.data(), static_cast<unsigned int>(groups.size()),
                                        log, &log_size, &pipeline), "创建 OptiX pipeline");
        check_optix(optixPipelineSetStackSizeFromCallDepths(pipeline, 2, 0, 0, 0, 2), "设置 OptiX stack");
    }

    void create_sbt() {
        RaygenRecord raygen{};
        check_optix(optixSbtRecordPackHeader(raygen_group, &raygen), "打包 raygen SBT");
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_raygen_record), sizeof(raygen)), "分配 raygen SBT");
        check_cuda(cudaMemcpy(reinterpret_cast<void*>(d_raygen_record), &raygen, sizeof(raygen), cudaMemcpyHostToDevice), "上传 raygen SBT");

        std::array<MissRecord, RAY_TYPE_COUNT> miss{};
        check_optix(optixSbtRecordPackHeader(miss_groups[0], &miss[0]), "打包 radiance miss SBT");
        check_optix(optixSbtRecordPackHeader(miss_groups[1], &miss[1]), "打包 shadow miss SBT");
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_miss_records), sizeof(miss)), "分配 miss SBT");
        check_cuda(cudaMemcpy(reinterpret_cast<void*>(d_miss_records), miss.data(), sizeof(miss), cudaMemcpyHostToDevice), "上传 miss SBT");

        const std::array<float3, 8> materials{
            make_float3(0.42f, 0.44f, 0.46f),
            make_float3(0.34f, 0.37f, 0.40f),
            make_float3(0.85f, 0.025f, 0.025f),
            make_float3(1.0f, 0.34f, 0.0f),
            make_float3(1.0f, 0.82f, 0.015f),
            make_float3(0.025f, 0.72f, 0.035f),
            make_float3(0.025f, 0.10f, 0.88f),
            make_float3(0.56f, 0.025f, 0.72f),
        };
        std::vector<HitRecord> hit_records(materials.size() * RAY_TYPE_COUNT);
        for (std::size_t material = 0; material < materials.size(); ++material) {
            HitRecord& radiance = hit_records[material * RAY_TYPE_COUNT];
            check_optix(optixSbtRecordPackHeader(hit_groups[0], &radiance), "打包 radiance hit SBT");
            radiance.data.vertices = reinterpret_cast<const float3*>(material == 0 ? plane.vertices : cube.vertices);
            radiance.data.diffuse = materials[material];
            HitRecord& shadow = hit_records[material * RAY_TYPE_COUNT + 1];
            check_optix(optixSbtRecordPackHeader(hit_groups[1], &shadow), "打包 shadow hit SBT");
        }
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_hit_records), hit_records.size() * sizeof(HitRecord)), "分配 hit SBT");
        check_cuda(cudaMemcpy(reinterpret_cast<void*>(d_hit_records), hit_records.data(), hit_records.size() * sizeof(HitRecord), cudaMemcpyHostToDevice), "上传 hit SBT");

        sbt.raygenRecord = d_raygen_record;
        sbt.missRecordBase = d_miss_records;
        sbt.missRecordStrideInBytes = sizeof(MissRecord);
        sbt.missRecordCount = RAY_TYPE_COUNT;
        sbt.hitgroupRecordBase = d_hit_records;
        sbt.hitgroupRecordStrideInBytes = sizeof(HitRecord);
        sbt.hitgroupRecordCount = static_cast<unsigned int>(hit_records.size());
    }

    void allocate_frame_buffers() {
        const std::size_t input_bytes = static_cast<std::size_t>(width) * height * sizeof(float4);
        const std::size_t output_bytes = static_cast<std::size_t>(output_width) * output_height * sizeof(uchar3);
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_noisy), input_bytes), "分配 noisy buffer");
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_albedo), input_bytes), "分配 albedo buffer");
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_normal), input_bytes), "分配 normal buffer");
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_denoised), input_bytes), "分配 denoised buffer");
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_tone_mapped), input_bytes), "分配 tone mapped buffer");
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_rgb), output_bytes), "分配 RGB 输出 buffer");
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_params), sizeof(LaunchParams)), "分配 launch params");
    }

    void create_denoiser() {
        OptixDenoiserOptions options{};
        options.guideAlbedo = 1;
        options.guideNormal = 1;
        options.denoiseAlpha = OPTIX_DENOISER_ALPHA_MODE_COPY;
        check_optix(optixDenoiserCreate(optix_context, OPTIX_DENOISER_MODEL_KIND_AOV, &options, &denoiser), "创建 OptiX denoiser");
        check_optix(optixDenoiserComputeMemoryResources(denoiser, width, height, &denoiser_sizes), "计算 denoiser 内存");
        denoiser_scratch_size = denoiser_sizes.withoutOverlapScratchSizeInBytes;
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_denoiser_state), denoiser_sizes.stateSizeInBytes), "分配 denoiser state");
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_denoiser_scratch), denoiser_scratch_size), "分配 denoiser scratch");
        check_optix(optixDenoiserSetup(denoiser, stream, width, height, d_denoiser_state, denoiser_sizes.stateSizeInBytes,
                                       d_denoiser_scratch, denoiser_scratch_size), "设置 OptiX denoiser");
        check_cuda(cudaStreamSynchronize(stream), "同步 denoiser 初始化");
    }

    OptixImage2D image(CUdeviceptr pointer) const {
        OptixImage2D result{};
        result.data = pointer;
        result.width = width;
        result.height = height;
        result.rowStrideInBytes = width * sizeof(float4);
        result.pixelStrideInBytes = sizeof(float4);
        result.format = OPTIX_PIXEL_FORMAT_FLOAT4;
        return result;
    }

    void update_camera(float phase) {
        const float3 eye = make_float3(0.02f * std::sin(phase), 0.02f * std::cos(phase), 1.0f);
        const float3 target = make_float3(0.0f, 0.0f, 0.02f);
        const float3 forward = normalize(sub(target, eye));
        const float3 right = normalize(cross(forward, make_float3(0.0f, 1.0f, 0.0f)));
        const float3 up = normalize(cross(right, forward));
        const float tan_half_vertical = std::tan(52.0f * 3.14159265359f / 360.0f);
        launch_params.eye = eye;
        launch_params.camera_w = forward;
        launch_params.camera_v = mul(up, -tan_half_vertical);
        launch_params.camera_u = mul(right, tan_half_vertical * static_cast<float>(width) / static_cast<float>(height));
        launch_params.wrist_position = add(eye, make_float3(0.03f, 0.02f, -0.04f));
    }

    RenderResult render(float camera_phase, bool move_instance) {
        const auto native_start = Clock::now();
        RenderResult result;
        result.pixels.resize(static_cast<std::size_t>(output_width) * output_height * 3);
        GpuTimer timer;

        if (move_instance) {
            const auto matrix = transform(0.055f, 0.055f, 0.055f, -0.28f + 0.015f * std::sin(camera_phase), -0.16f, 0.001f);
            set_instance(5, cube.handle, 2, matrix);
            timer.start(stream);
            build_ias(OPTIX_BUILD_OPERATION_UPDATE);
            result.timings_ms["ias_update"] = timer.stop(stream);
        }

        update_camera(camera_phase);
        launch_params.color = reinterpret_cast<float4*>(d_noisy);
        launch_params.albedo = reinterpret_cast<float4*>(d_albedo);
        launch_params.normal = reinterpret_cast<float4*>(d_normal);
        launch_params.width = width;
        launch_params.height = height;
        launch_params.samples = samples;
        launch_params.frame_index = frame_index++;
        launch_params.max_depth = 4;
        launch_params.key_light.corner = make_float3(-0.25f, -0.10f, 0.62f);
        launch_params.key_light.edge_u = make_float3(0.50f, 0.0f, 0.0f);
        launch_params.key_light.edge_v = make_float3(0.0f, 0.50f, 0.0f);
        launch_params.key_light.normal = make_float3(0.0f, 0.0f, -1.0f);
        launch_params.key_light.emission = make_float3(6.5f, 6.5f, 6.5f);
        launch_params.wrist_emission = make_float3(0.018f, 0.017f, 0.015f);
        launch_params.traversable = ias_handle;

        timer.start(stream);
        check_cuda(cudaMemcpyAsync(reinterpret_cast<void*>(d_params), &launch_params, sizeof(launch_params), cudaMemcpyHostToDevice, stream), "上传 launch params");
        result.timings_ms["params_upload"] = timer.stop(stream);

        timer.start(stream);
        check_optix(optixLaunch(pipeline, stream, d_params, sizeof(launch_params), &sbt, width, height, 1), "执行 OptiX launch");
        result.timings_ms["render"] = timer.stop(stream);

        OptixDenoiserGuideLayer guides{};
        guides.albedo = image(d_albedo);
        guides.normal = image(d_normal);
        OptixDenoiserLayer layer{};
        layer.input = image(d_noisy);
        layer.output = image(d_denoised);
        OptixDenoiserParams denoiser_params{};
        timer.start(stream);
        check_optix(optixDenoiserInvoke(denoiser, stream, &denoiser_params, d_denoiser_state, denoiser_sizes.stateSizeInBytes,
                                        &guides, &layer, 1, 0, 0, d_denoiser_scratch, denoiser_scratch_size), "执行 OptiX denoiser");
        result.timings_ms["denoise"] = timer.stop(stream);

        timer.start(stream);
        launch_neutral_tone_map(reinterpret_cast<float4*>(d_denoised), reinterpret_cast<float4*>(d_tone_mapped), width, height, stream);
        result.timings_ms["tone_map"] = timer.stop(stream);

        timer.start(stream);
        if (width == output_width && height == output_height) {
            launch_rgb_output(reinterpret_cast<float4*>(d_tone_mapped), reinterpret_cast<uchar3*>(d_rgb), width, height, stream);
        } else {
            launch_nis_scaler(reinterpret_cast<float4*>(d_tone_mapped), reinterpret_cast<uchar3*>(d_rgb),
                              width, height, output_width, output_height, stream);
        }
        result.timings_ms["nis_or_rgb"] = timer.stop(stream);

        timer.start(stream);
        check_cuda(cudaMemcpyAsync(result.pixels.data(), reinterpret_cast<void*>(d_rgb), result.pixels.size(), cudaMemcpyDeviceToHost, stream), "回读主机 RGB 像素");
        result.timings_ms["readback"] = timer.stop(stream);
        result.timings_ms["native_wall"] = elapsed_ms(native_start);
        return result;
    }

    void cleanup() noexcept {
        if (cuda_context) cuCtxSetCurrent(cuda_context);
        if (denoiser) optixDenoiserDestroy(denoiser);
        if (pipeline) optixPipelineDestroy(pipeline);
        if (raygen_group) optixProgramGroupDestroy(raygen_group);
        for (auto group : miss_groups) if (group) optixProgramGroupDestroy(group);
        for (auto group : hit_groups) if (group) optixProgramGroupDestroy(group);
        if (module) optixModuleDestroy(module);
        const std::array<CUdeviceptr, 17> allocations{
            d_denoiser_state, d_denoiser_scratch, d_noisy, d_albedo, d_normal, d_denoised, d_tone_mapped, d_rgb, d_params,
            d_raygen_record, d_miss_records, d_hit_records, d_instances, d_ias_temp, d_ias_output, cube.vertices, cube.output,
        };
        for (CUdeviceptr allocation : allocations) if (allocation) cudaFree(reinterpret_cast<void*>(allocation));
        if (plane.vertices) cudaFree(reinterpret_cast<void*>(plane.vertices));
        if (plane.output) cudaFree(reinterpret_cast<void*>(plane.output));
        if (optix_context) optixDeviceContextDestroy(optix_context);
        if (stream) cudaStreamDestroy(stream);
        if (cuda_context) cuCtxDestroy(cuda_context);
    }

    unsigned int width;
    unsigned int height;
    unsigned int output_width;
    unsigned int output_height;
    unsigned int samples;
    unsigned int frame_index{};
    CUdevice device{};
    CUcontext cuda_context{};
    cudaStream_t stream{};
    OptixDeviceContext optix_context{};
    Gas cube{};
    Gas plane{};
    std::vector<OptixInstance> instances;
    CUdeviceptr d_instances{};
    CUdeviceptr d_ias_temp{};
    CUdeviceptr d_ias_output{};
    OptixAccelBufferSizes ias_sizes{};
    OptixTraversableHandle ias_handle{};
    OptixPipelineCompileOptions pipeline_options{};
    OptixModule module{};
    OptixProgramGroup raygen_group{};
    std::array<OptixProgramGroup, 2> miss_groups{};
    std::array<OptixProgramGroup, 2> hit_groups{};
    OptixPipeline pipeline{};
    OptixShaderBindingTable sbt{};
    CUdeviceptr d_raygen_record{};
    CUdeviceptr d_miss_records{};
    CUdeviceptr d_hit_records{};
    CUdeviceptr d_noisy{};
    CUdeviceptr d_albedo{};
    CUdeviceptr d_normal{};
    CUdeviceptr d_denoised{};
    CUdeviceptr d_tone_mapped{};
    CUdeviceptr d_rgb{};
    CUdeviceptr d_params{};
    OptixDenoiser denoiser{};
    OptixDenoiserSizes denoiser_sizes{};
    CUdeviceptr d_denoiser_state{};
    CUdeviceptr d_denoiser_scratch{};
    std::size_t denoiser_scratch_size{};
    LaunchParams launch_params{};
    std::unordered_map<std::string, double> cold;
};

OptixProbeRenderer::OptixProbeRenderer(unsigned int width, unsigned int height, unsigned int output_width, unsigned int output_height, unsigned int samples)
    : impl_(std::make_unique<Impl>(width, height, output_width, output_height, samples)) {}

OptixProbeRenderer::~OptixProbeRenderer() = default;

RenderResult OptixProbeRenderer::render_frame(float camera_phase, bool move_instance) {
    return impl_->render(camera_phase, move_instance);
}

std::unordered_map<std::string, double> OptixProbeRenderer::cold_start_timings_ms() const {
    return impl_->cold;
}

std::unordered_map<std::string, std::string> OptixProbeRenderer::environment() const {
    int runtime_version = 0;
    int driver_version = 0;
    cudaRuntimeGetVersion(&runtime_version);
    cudaDriverGetVersion(&driver_version);
    char device_name[256]{};
    cuDeviceGetName(device_name, sizeof(device_name), impl_->device);
    return {
        {"gpu", device_name},
        {"cuda_runtime", std::format("{}.{}", runtime_version / 1000, (runtime_version % 1000) / 10)},
        {"cuda_driver_api", std::format("{}.{}", driver_version / 1000, (driver_version % 1000) / 10)},
        {"optix", std::format("{}.{}.{}", OPTIX_VERSION / 10000, (OPTIX_VERSION % 10000) / 100, OPTIX_VERSION % 100)},
        {"cuda_architecture", "sm_120"},
        {"scene_triangles", "6520 instanced / 3212 unique GAS"},
        {"nis", "NVIDIAImageScaling v1.0.3 CUDA 语义移植"},
    };
}

unsigned int OptixProbeRenderer::output_width() const {
    return impl_->output_width;
}

unsigned int OptixProbeRenderer::output_height() const {
    return impl_->output_height;
}
