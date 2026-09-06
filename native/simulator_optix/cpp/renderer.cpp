// NativeRenderer 实现（#924：#914 P0 内核按生产接口重构）。
// 与 P0 的关键差异：程序化场景删除（网格/材质/实例/相机/光全部由 Python 侧
// desc 推入）；GAS 按唯一网格构建缓存；SBT 材质记录来自 Python 目录（删除
// 硬编码 8 色数组）；输出 BGR（删除 Python 全帧换通道复制）；close 幂等且
// close 后 prepare/render 明确报错。零文件 I/O、零 Python 回调。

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
#include <unordered_set>
#include <utility>
#include <vector>

namespace {

using Clock = std::chrono::steady_clock;

// 4 反弹漫反射 GI 契约（P0 实测 200ms 内的采样深度，不随帧变化）
constexpr unsigned int kMaxDepth = 4;

template <typename Data>
struct alignas(OPTIX_SBT_RECORD_ALIGNMENT) SbtRecord {
    char header[OPTIX_SBT_RECORD_HEADER_SIZE];
    Data data;
};

using RaygenRecord = SbtRecord<EmptyRecordData>;
using MissRecord = SbtRecord<EmptyRecordData>;
using HitRecord = SbtRecord<HitGroupData>;

// 纹理资源（#955）：cudaArray + texture object 的 RAII 包装。释放顺序固定为
// destroy texture object → free array（先销毁引用方再释放被引用方）；swap 语义
// 由移动赋值/析构自动完成——新资源全部成功后换入，中途失败旧资源保持。
struct TextureResource {
    cudaArray_t array{};
    cudaTextureObject_t object{};
    unsigned int width{};
    unsigned int height{};
    std::string fingerprint;
    std::string map_type;

    TextureResource() = default;
    TextureResource(const TextureResource&) = delete;
    TextureResource& operator=(const TextureResource&) = delete;
    TextureResource(TextureResource&& other) noexcept
        : array(std::exchange(other.array, nullptr)),
          object(std::exchange(other.object, 0)),
          width(std::exchange(other.width, 0u)),
          height(std::exchange(other.height, 0u)),
          fingerprint(std::move(other.fingerprint)),
          map_type(std::move(other.map_type)) {}
    TextureResource& operator=(TextureResource&& other) noexcept {
        if (this != &other) {
            release();
            array = std::exchange(other.array, nullptr);
            object = std::exchange(other.object, 0u);
            width = std::exchange(other.width, 0u);
            height = std::exchange(other.height, 0u);
            fingerprint = std::move(other.fingerprint);
            map_type = std::move(other.map_type);
        }
        return *this;
    }
    ~TextureResource() {
        release();
    }

    void release() noexcept {
        if (object) {
            cudaDestroyTextureObject(object);
            object = 0;
        }
        if (array) {
            cudaFreeArray(array);
            array = nullptr;
        }
    }
};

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

float3 to_float3(const std::array<float, 3>& value) {
    return make_float3(value[0], value[1], value[2]);
}

// 材质数值字段校验（prepare/update_materials 共用单点）：diffuse 有限 + PBR 四参数 [0,1]
void validate_material_params(const MaterialInput& material) {
    for (float element : material.diffuse) {
        if (!std::isfinite(element)) {
            throw std::invalid_argument(std::format("材质 {} 的反照率包含非有限浮点数", material.id));
        }
    }
    for (float param : {material.metalness, material.roughness, material.clearcoat, material.clearcoat_roughness}) {
        if (!std::isfinite(param) || param < 0.0f || param > 1.0f) {
            throw std::invalid_argument(std::format("材质 {} 的 PBR 参数必须是 [0,1] 内数值，得到 {}", material.id, param));
        }
    }
    for (float repeat : {material.repeat_u, material.repeat_v}) {
        if (!std::isfinite(repeat) || repeat <= 0.0f) {
            throw std::invalid_argument(std::format("材质 {} 的纹理 repeat 必须是正数，得到 {}", material.id, repeat));
        }
    }
}

bool finite12(const std::array<float, 12>& value) {
    for (float element : value) {
        if (!std::isfinite(element)) {
            return false;
        }
    }
    return true;
}

bool finite3(const std::array<float, 3>& value) {
    return std::isfinite(value[0]) && std::isfinite(value[1]) && std::isfinite(value[2]);
}

void optix_log(unsigned int level, const char* tag, const char* message, void*) {
    if (level <= 2) {
        OutputDebugStringA(std::format("[OptiX][{}][{}] {}\n", level, tag, message).c_str());
    }
}

std::string driver_error_text(CUresult result) {
    const char* name = nullptr;
    const char* description = nullptr;
    cuGetErrorName(result, &name);
    cuGetErrorString(result, &description);
    return std::format("{} ({})", description ? description : "未知错误", name ? name : "未知");
}

std::string cuda_version_text(int version) {
    return std::format("{}.{}", version / 1000, (version % 1000) / 10);
}

std::string optix_version_text() {
    return std::format("{}.{}.{}", OPTIX_VERSION / 10000, (OPTIX_VERSION % 10000) / 100, OPTIX_VERSION % 100);
}

std::string msvc_version_text() {
#ifdef _MSC_FULL_VER
    return std::format("{}.{}.{}", _MSC_FULL_VER / 10000000, (_MSC_FULL_VER / 100000) % 100, _MSC_FULL_VER % 100000);
#else
    return "非 MSVC 构建";
#endif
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

RuntimeProbe probe_runtime() {
    RuntimeProbe probe{};
    probe.optix = optix_version_text();
    int runtime_version = 0;
    cudaRuntimeGetVersion(&runtime_version);
    probe.cuda_runtime = cuda_version_text(runtime_version);
    const CUresult init = cuInit(0);
    if (init != CUDA_SUCCESS) {
        probe.reason = std::format("cuInit 失败：{}", driver_error_text(init));
        return probe;
    }
    int driver_version = 0;
    cuDriverGetVersion(&driver_version);
    probe.cuda_driver_api = cuda_version_text(driver_version);
    CUdevice device{};
    const CUresult device_result = cuDeviceGet(&device, 0);
    if (device_result != CUDA_SUCCESS) {
        probe.reason = std::format("cuDeviceGet 失败：{}", driver_error_text(device_result));
        return probe;
    }
    char device_name[256]{};
    cuDeviceGetName(device_name, sizeof(device_name), device);
    probe.gpu = device_name;
    int major = 0;
    int minor = 0;
    cuDeviceGetAttribute(&major, CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MAJOR, device);
    cuDeviceGetAttribute(&minor, CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MINOR, device);
    probe.compute_capability = std::format("{}.{}", major, minor);
    // 首期唯一认证架构 sm_120（ADR 0025；不声明支持其他架构）
    probe.available = major == 12 && minor == 0;
    if (!probe.available) {
        probe.reason = std::format("compute capability {}.{} 不在认证范围（仅 sm_120）", major, minor);
    }
    return probe;
}

class NativeRenderer::Impl {
public:
    Impl(unsigned int width, unsigned int height, unsigned int output_width, unsigned int output_height, unsigned int samples)
        : width(width), height(height), output_width(output_width), output_height(output_height), samples(samples) {
        if (width == 0 || height == 0 || output_width == 0 || output_height == 0 || samples == 0) {
            throw std::invalid_argument("分辨率和采样数必须为正数");
        }
        try {
            auto total_start = Clock::now();
            auto stage_start = Clock::now();
            initialize_cuda();
            initialize_optix();
            cold["optix_context"] = elapsed_ms(stage_start);

            stage_start = Clock::now();
            create_pipeline();
            cold["pipeline"] = elapsed_ms(stage_start);

            stage_start = Clock::now();
            allocate_frame_buffers();
            create_denoiser();
            cold["buffers_denoiser"] = elapsed_ms(stage_start);
            cold["init_total"] = elapsed_ms(total_start);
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
        CUdeviceptr texcoords{};  // 可选 UV buffer（0 = 无 UV；#955）
        CUdeviceptr output{};
        OptixTraversableHandle handle{};
        unsigned int vertex_count{};
    };

    // ---- CUDA/OptiX 显式上下文（构造期一次）----
    void initialize_cuda() {
        auto stage_start = Clock::now();
        check_driver(cuInit(0), "初始化 CUDA Driver");
        check_driver(cuDeviceGet(&device, 0), "获取 CUDA 设备");
        int major = 0;
        int minor = 0;
        cuDeviceGetAttribute(&major, CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MAJOR, device);
        cuDeviceGetAttribute(&minor, CU_DEVICE_ATTRIBUTE_COMPUTE_CAPABILITY_MINOR, device);
        if (major != 12 || minor != 0) {
            throw std::runtime_error(std::format("compute capability {}.{} 不在认证范围（仅 sm_120）", major, minor));
        }
        check_driver(cuCtxCreate(&cuda_context, 0, device), "显式创建 CUDA context");
        check_cuda(cudaStreamCreate(&stream), "创建 CUDA stream");
        cold["cuda_context"] = elapsed_ms(stage_start);
    }

    void initialize_optix() {
        check_optix(optixInit(), "初始化 OptiX 函数表");
        OptixDeviceContextOptions context_options{};
        context_options.logCallbackFunction = optix_log;
        context_options.logCallbackLevel = 2;
        check_optix(optixDeviceContextCreate(cuda_context, &context_options, &optix_context), "创建 OptiX context");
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
        check_optix(optixModuleCreate(optix_context, &module_options, &pipeline_options, OPTIX_DEVICE_PTX,
                                      std::strlen(OPTIX_DEVICE_PTX), log, &log_size, &module), "创建 OptiX module");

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

        // 4 反弹 GI 的 trace 深度预算（radiance + shadow 两类 ray，P0 契约）
        std::array<OptixProgramGroup, 5> groups{raygen_group, miss_groups[0], miss_groups[1], hit_groups[0], hit_groups[1]};
        OptixPipelineLinkOptions link_options{};
        link_options.maxTraceDepth = 2;
        log_size = sizeof(log);
        check_optix(optixPipelineCreate(optix_context, &pipeline_options, &link_options, groups.data(), static_cast<unsigned int>(groups.size()),
                                        log, &log_size, &pipeline), "创建 OptiX pipeline");
        check_optix(optixPipelineSetStackSizeFromCallDepths(pipeline, 2, 0, 0, 0, 2), "设置 OptiX stack");
    }

    // ---- 静态场景（prepare：唯一网格 GAS + 材质 SBT）----
    void prepare(const std::vector<MeshInput>& meshes, const std::vector<MaterialInput>& materials) {
        if (closed) {
            throw std::runtime_error("NativeRenderer 已 close，不能再 prepare（幂等关闭后须新建实例）");
        }
        // 多实例纪律：线程当前 context 可能被其他实例抢占，入口显式归位
        check_driver(cuCtxSetCurrent(cuda_context), "切换 CUDA context");
        validate_scene(meshes, materials);
        release_scene();
        auto total_start = Clock::now();

        auto stage_start = Clock::now();
        mesh_gas_.clear();
        mesh_gas_.reserve(meshes.size());
        for (const MeshInput& mesh : meshes) {
            mesh_gas_.push_back(build_mesh_gas(mesh));
        }
        cold["gas_build"] = elapsed_ms(stage_start);

        stage_start = Clock::now();
        num_materials_ = static_cast<unsigned int>(materials.size());
        create_sbt(meshes, materials);
        cold["sbt"] = elapsed_ms(stage_start);
        cold["prepare_total"] = elapsed_ms(total_start);
        scene_ready = true;
    }

    static void validate_scene(const std::vector<MeshInput>& meshes, const std::vector<MaterialInput>& materials) {
        if (meshes.empty()) {
            throw std::invalid_argument("静态场景至少包含一个网格");
        }
        if (materials.empty()) {
            throw std::invalid_argument("静态场景至少包含一档材质");
        }
        for (const MeshInput& mesh : meshes) {
            if (mesh.vertices.size() < 9 || mesh.vertices.size() % 3 != 0) {
                throw std::invalid_argument(std::format("网格 {} 的顶点浮点数必须 >=9 且为 3 的倍数（三角面汤），得到 {}",
                                                        mesh.id, mesh.vertices.size()));
            }
            for (float element : mesh.vertices) {
                if (!std::isfinite(element)) {
                    throw std::invalid_argument(std::format("网格 {} 的顶点包含非有限浮点数", mesh.id));
                }
            }
            // UV 数量与有限值（#955）：空 = 无 UV；非空 = 每顶点 2 float 且与顶点数一致
            if (!mesh.texcoords.empty()) {
                if (mesh.texcoords.size() != mesh.vertices.size() / 3 * 2) {
                    throw std::invalid_argument(std::format("网格 {} 的 texcoords 数量 {} 必须等于顶点数×2（{}）",
                                                            mesh.id, mesh.texcoords.size(), mesh.vertices.size() / 3 * 2));
                }
                for (float element : mesh.texcoords) {
                    if (!std::isfinite(element)) {
                        throw std::invalid_argument(std::format("网格 {} 的 texcoords 包含非有限浮点数", mesh.id));
                    }
                }
            }
        }
        for (const MaterialInput& material : materials) {
            validate_material_params(material);
        }
        // 同一族资源允许被多个材质记录共享；texture_bindings_ 在 create_sbt 中
        // 收集所有命中记录，update_textures 一次 patch 全部消费者。
    }

    // 按唯一网格构建并缓存 GAS（替代 P0 只接受 make_unit_cube/make_unit_plane 的 build_gas）；
    // 顶点与可选 UV 一并上传（GAS 构建只消费顶点，UV 供 closest-hit 纹理采样，#955）
    Gas build_mesh_gas(const MeshInput& mesh) {
        const std::size_t vertex_count = mesh.vertices.size() / 3;
        std::vector<float3> vertices(vertex_count);
        for (std::size_t index = 0; index < vertex_count; ++index) {
            vertices[index] = make_float3(mesh.vertices[index * 3], mesh.vertices[index * 3 + 1], mesh.vertices[index * 3 + 2]);
        }
        std::vector<float2> texcoords;
        if (!mesh.texcoords.empty()) {
            texcoords.resize(vertex_count);
            for (std::size_t index = 0; index < vertex_count; ++index) {
                texcoords[index] = make_float2(mesh.texcoords[index * 2], mesh.texcoords[index * 2 + 1]);
            }
        }
        Gas gas{};
        gas.vertex_count = static_cast<unsigned int>(vertex_count);
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&gas.vertices), vertices.size() * sizeof(float3)), "分配 GAS 顶点");
        check_cuda(cudaMemcpy(reinterpret_cast<void*>(gas.vertices), vertices.data(), vertices.size() * sizeof(float3), cudaMemcpyHostToDevice), "上传 GAS 顶点");
        if (!texcoords.empty()) {
            try {
                check_cuda(cudaMalloc(reinterpret_cast<void**>(&gas.texcoords), texcoords.size() * sizeof(float2)), "分配 GAS UV");
                check_cuda(cudaMemcpy(reinterpret_cast<void*>(gas.texcoords), texcoords.data(), texcoords.size() * sizeof(float2), cudaMemcpyHostToDevice), "上传 GAS UV");
            } catch (...) {
                cudaFree(reinterpret_cast<void*>(gas.vertices));  // 评审 m3：UV 失败不泄漏已上传顶点
                throw;
            }
        }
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
        try {
            check_cuda(cudaMalloc(reinterpret_cast<void**>(&temporary), sizes.tempSizeInBytes), "分配 GAS 临时内存");
            check_cuda(cudaMalloc(reinterpret_cast<void**>(&gas.output), sizes.outputSizeInBytes), "分配 GAS 输出内存");
            check_optix(optixAccelBuild(optix_context, stream, &options, &input, 1, temporary, sizes.tempSizeInBytes,
                                        gas.output, sizes.outputSizeInBytes, &gas.handle, nullptr, 0), "构建 GAS");
            check_cuda(cudaStreamSynchronize(stream), "同步 GAS 构建");
        } catch (...) {
            if (temporary) cudaFree(reinterpret_cast<void*>(temporary));
            throw;
        }
        check_cuda(cudaFree(reinterpret_cast<void*>(temporary)), "释放 GAS 临时内存");
        return gas;
    }

    // 材质 SBT：记录表 = 网格 x 材质（实例 sbtOffset 定位），删除 P0 硬编码 8 色数组。
    // host 副本 hit_records_ 留存（#955：update_textures 增量 patch 只回写命中的
    // record，不整表重传）；纹理绑定表 texture_bindings_ 记 texture_id → 命中的
    // radiance record 索引（shadow record 不需要纹理）。
    void create_sbt(const std::vector<MeshInput>& meshes, const std::vector<MaterialInput>& materials) {
        RaygenRecord raygen{};
        check_optix(optixSbtRecordPackHeader(raygen_group, &raygen), "打包 raygen SBT");
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_raygen_record), sizeof(raygen)), "分配 raygen SBT");
        check_cuda(cudaMemcpy(reinterpret_cast<void*>(d_raygen_record), &raygen, sizeof(raygen), cudaMemcpyHostToDevice), "上传 raygen SBT");

        std::array<MissRecord, RAY_TYPE_COUNT> miss{};
        check_optix(optixSbtRecordPackHeader(miss_groups[0], &miss[0]), "打包 radiance miss SBT");
        check_optix(optixSbtRecordPackHeader(miss_groups[1], &miss[1]), "打包 shadow miss SBT");
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_miss_records), sizeof(miss)), "分配 miss SBT");
        check_cuda(cudaMemcpy(reinterpret_cast<void*>(d_miss_records), miss.data(), sizeof(miss), cudaMemcpyHostToDevice), "上传 miss SBT");

        hit_records_.assign(static_cast<std::size_t>(meshes.size()) * materials.size() * RAY_TYPE_COUNT, HitRecord{});
        texture_bindings_.clear();
        texture_roles_.clear();
        mesh_has_uv_.assign(meshes.size(), false);
        material_texture_ids_.assign(materials.size(), std::string{});
        material_roughness_texture_ids_.assign(materials.size(), std::string{});
        material_normal_texture_ids_.assign(materials.size(), std::string{});
        for (std::size_t mesh = 0; mesh < meshes.size(); ++mesh) {
            mesh_has_uv_[mesh] = !meshes[mesh].texcoords.empty();
        }
        for (std::size_t material = 0; material < materials.size(); ++material) {
            material_texture_ids_[material] = materials[material].texture_id;
            material_roughness_texture_ids_[material] = materials[material].roughness_texture_id;
            material_normal_texture_ids_[material] = materials[material].normal_texture_id;
        }
        for (std::size_t mesh = 0; mesh < meshes.size(); ++mesh) {
            for (std::size_t material = 0; material < materials.size(); ++material) {
                const std::size_t record = (mesh * materials.size() + material) * RAY_TYPE_COUNT;
                HitRecord& radiance = hit_records_[record];
                check_optix(optixSbtRecordPackHeader(hit_groups[0], &radiance), "打包 radiance hit SBT");
                radiance.data.vertices = reinterpret_cast<const float3*>(mesh_gas_[mesh].vertices);
                radiance.data.texcoords = reinterpret_cast<const float2*>(mesh_gas_[mesh].texcoords);
                radiance.data.diffuse = to_float3(materials[material].diffuse);
                radiance.data.metalness = materials[material].metalness;
                radiance.data.roughness = materials[material].roughness;
                radiance.data.clearcoat = materials[material].clearcoat;
                radiance.data.clearcoat_roughness = materials[material].clearcoat_roughness;
                radiance.data.texture = 0;
                radiance.data.has_texture = 0;
                radiance.data.roughness_texture = 0;
                radiance.data.has_roughness_texture = 0;
                radiance.data.normal_texture = 0;
                radiance.data.has_normal_texture = 0;
                radiance.data.repeat_u = materials[material].repeat_u;
                radiance.data.repeat_v = materials[material].repeat_v;
                // 纹理绑定只登记带 UV 的网格（评审 M1：无 UV 网格 × 纹理材质的
                // record 不进 patch 表——device closest-hit 在 has_texture 时无条件
                // 解引用 texcoords，无 UV 组合会被实例级校验显式拒绝而非静默无纹理）
                if (!materials[material].texture_id.empty() && mesh_has_uv_[mesh]) {
                    texture_bindings_[materials[material].texture_id].push_back(record);
                    texture_roles_[materials[material].texture_id] = "albedo";
                }
                if (!materials[material].roughness_texture_id.empty() && mesh_has_uv_[mesh]) {
                    texture_bindings_[materials[material].roughness_texture_id].push_back(record);
                    texture_roles_[materials[material].roughness_texture_id] = "roughness";
                }
                if (!materials[material].normal_texture_id.empty() && mesh_has_uv_[mesh]) {
                    texture_bindings_[materials[material].normal_texture_id].push_back(record);
                    texture_roles_[materials[material].normal_texture_id] = "normal";
                }
                HitRecord& shadow = hit_records_[record + 1];
                check_optix(optixSbtRecordPackHeader(hit_groups[1], &shadow), "打包 shadow hit SBT");
            }
        }
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_hit_records), hit_records_.size() * sizeof(HitRecord)), "分配 hit SBT");
        check_cuda(cudaMemcpy(reinterpret_cast<void*>(d_hit_records), hit_records_.data(), hit_records_.size() * sizeof(HitRecord), cudaMemcpyHostToDevice), "上传 hit SBT");

        sbt.raygenRecord = d_raygen_record;
        sbt.missRecordBase = d_miss_records;
        sbt.missRecordStrideInBytes = sizeof(MissRecord);
        sbt.missRecordCount = RAY_TYPE_COUNT;
        sbt.hitgroupRecordBase = d_hit_records;
        sbt.hitgroupRecordStrideInBytes = sizeof(HitRecord);
        sbt.hitgroupRecordCount = static_cast<unsigned int>(hit_records_.size());
    }

    // ---- 纹理增量热更新（#955）：RGB8 → CUDA array → texture object → SBT patch ----
    void update_textures(const std::vector<TextureInput>& textures) {
        if (closed) {
            throw std::runtime_error("NativeRenderer 已 close，不能再 update_textures（幂等关闭后须新建实例）");
        }
        if (!scene_ready) {
            throw std::runtime_error("必须先 prepare 静态场景，才能 update_textures");
        }
        check_driver(cuCtxSetCurrent(cuda_context), "切换 CUDA context");
        const auto stage_start = Clock::now();
        std::unordered_set<std::string> seen;
        std::vector<std::pair<std::string, TextureResource>> candidates;
        candidates.reserve(textures.size());
        for (const TextureInput& texture : textures) {
            if (!seen.insert(texture.id).second) {
                throw std::invalid_argument(std::format("纹理更新列表包含重复 id: {}", texture.id));
            }
            const auto binding = texture_bindings_.find(texture.id);
            if (binding == texture_bindings_.end()) {
                throw std::invalid_argument(std::format("纹理 id {} 未在静态场景材质目录内声明", texture.id));
            }
            const auto existing = textures_.find(texture.id);
            if (existing != textures_.end() && existing->second.fingerprint == texture.fingerprint) {
                continue;  // 指纹未变：零上传（调用方已过滤，此处兜底短路）
            }
            candidates.emplace_back(texture.id, create_texture_resource(texture));
        }
        // 整个 map 列表作为一个候选事务：全部资源创建成功后才 patch SBT；任一
        // device 写失败，恢复已写记录并由候选 RAII 释放新资源，旧资源不变。
        std::vector<std::pair<std::size_t, HitRecord>> rollback;
        std::unordered_set<std::size_t> rollback_seen;
        try {
            for (auto& [texture_id, resource] : candidates) {
                const auto binding = texture_bindings_.at(texture_id);
                const auto role = texture_roles_.at(texture_id);
                for (std::size_t record : binding) {
                    if (rollback_seen.insert(record).second) {
                        rollback.emplace_back(record, hit_records_[record]);
                    }
                    if (role == "albedo") {
                        hit_records_[record].data.texture = resource.object;
                        hit_records_[record].data.has_texture = 1;
                    } else if (role == "roughness") {
                        hit_records_[record].data.roughness_texture = resource.object;
                        hit_records_[record].data.has_roughness_texture = 1;
                    } else if (role == "normal") {
                        hit_records_[record].data.normal_texture = resource.object;
                        hit_records_[record].data.has_normal_texture = 1;
                    }
                    check_cuda(cudaMemcpy(reinterpret_cast<void*>(d_hit_records + record * sizeof(HitRecord)),
                                          &hit_records_[record], sizeof(HitRecord), cudaMemcpyHostToDevice),
                               std::format("回写纹理 hit SBT（{}）", texture_id).c_str());
                }
            }
        } catch (...) {
            for (const auto& [record, previous] : rollback) {
                hit_records_[record] = previous;
                cudaMemcpy(reinterpret_cast<void*>(d_hit_records + record * sizeof(HitRecord)),
                           &hit_records_[record], sizeof(HitRecord), cudaMemcpyHostToDevice);
            }
            throw;
        }
        for (auto& [texture_id, resource] : candidates) {
            textures_[texture_id] = std::move(resource);
        }
        pending_texture_ms_ += elapsed_ms(stage_start);
    }

    // ---- 材质参数增量热更新（#959）：只 patch 变化材质的 SBT 数值字段 ----
    // 结构与已 prepare 目录不一致（数量/纹理绑定变化）抛错——调用方改走 prepare；
    // 复用 update_textures 的逐 record cudaMemcpy + 失败回滚模式，GAS/IAS 不动。
    void update_materials(const std::vector<MaterialInput>& materials) {
        if (closed) {
            throw std::runtime_error("NativeRenderer 已 close，不能再 update_materials（幂等关闭后须新建实例）");
        }
        if (!scene_ready) {
            throw std::runtime_error("必须先 prepare 静态场景，才能 update_materials");
        }
        check_driver(cuCtxSetCurrent(cuda_context), "切换 CUDA context");
        if (materials.size() != num_materials_) {
            throw std::invalid_argument(std::format("材质数量 {} 与已 prepare 目录 {} 不一致（须 prepare）",
                                                    materials.size(), num_materials_));
        }
        const auto stage_start = Clock::now();
        bool any_patched = false;
        std::vector<std::pair<std::size_t, HitRecord>> rollback;
        rollback.reserve(hit_records_.size());
        for (std::size_t material = 0; material < materials.size(); ++material) {
            const MaterialInput& next = materials[material];
            if (next.texture_id != material_texture_ids_[material]
                || next.roughness_texture_id != material_roughness_texture_ids_[material]
                || next.normal_texture_id != material_normal_texture_ids_[material]) {
                throw std::invalid_argument(std::format("材质 {} 的纹理绑定变化（{} → {}），纹理链不归热更新（须 prepare）",
                                                        next.id, material_texture_ids_[material], next.texture_id));
            }
            validate_material_params(next);
        }
        try {
            for (std::size_t material = 0; material < materials.size(); ++material) {
                const MaterialInput& next = materials[material];
                // 与 mesh=0 的 radiance record 比对（同材质各网格 record 参数一致）
                HitGroupData& current = hit_records_[material * RAY_TYPE_COUNT].data;
                const float3 diffuse = to_float3(next.diffuse);
                if (current.diffuse.x == diffuse.x && current.diffuse.y == diffuse.y && current.diffuse.z == diffuse.z &&
                    current.metalness == next.metalness && current.roughness == next.roughness &&
                    current.clearcoat == next.clearcoat && current.clearcoat_roughness == next.clearcoat_roughness) {
                    continue;  // 数值未变：零 patch
                }
                for (std::size_t mesh = 0; mesh < mesh_gas_.size(); ++mesh) {
                    const std::size_t record = (mesh * num_materials_ + material) * RAY_TYPE_COUNT;
                    rollback.emplace_back(record, hit_records_[record]);
                    hit_records_[record].data.diffuse = diffuse;
                    hit_records_[record].data.metalness = next.metalness;
                    hit_records_[record].data.roughness = next.roughness;
                    hit_records_[record].data.clearcoat = next.clearcoat;
                    hit_records_[record].data.clearcoat_roughness = next.clearcoat_roughness;
                    check_cuda(cudaMemcpy(reinterpret_cast<void*>(d_hit_records + record * sizeof(HitRecord)),
                                          &hit_records_[record], sizeof(HitRecord), cudaMemcpyHostToDevice),
                               std::format("回写材质 hit SBT（{}）", next.id).c_str());
                }
                any_patched = true;
            }
        } catch (...) {
            for (const auto& [record, previous] : rollback) {
                hit_records_[record] = previous;
                cudaMemcpy(reinterpret_cast<void*>(d_hit_records + record * sizeof(HitRecord)),
                           &hit_records_[record], sizeof(HitRecord), cudaMemcpyHostToDevice);
            }
            throw;
        }
        // 零变化短路：没有任何材质被 patch 时不产生 material_update 分段
        if (any_patched) {
            pending_material_ms_ += elapsed_ms(stage_start);
        }
    }

    // R8/RGB8（逐行紧密、图像首行在数组头）→ uchar4 CUDA array（alpha=255、行序预
    // 翻转）：uv(0,0) 采样数组首行 = 图像末行——与 Three.js PlaneGeometry +
    // TextureLoader（flipY）同一最终朝向，方向由 GPU 四象限纹理测试锁定
    TextureResource create_texture_resource(const TextureInput& texture) {
        const std::size_t pixel_count = static_cast<std::size_t>(texture.width) * texture.height;
        if (texture.channels != 1 && texture.channels != 3) {
            throw std::invalid_argument(std::format("纹理 {} 通道数非法: {}", texture.id, texture.channels));
        }
        if (texture.bytes.size() != pixel_count * texture.channels) {
            throw std::invalid_argument(std::format("纹理 {} 的 bytes 长度不等于 width*height*channels", texture.id));
        }
        std::vector<uchar4> packed(pixel_count);
        for (unsigned int row = 0; row < texture.height; ++row) {
            const std::size_t source_row = static_cast<std::size_t>(texture.height - 1 - row);
            for (unsigned int column = 0; column < texture.width; ++column) {
                const std::size_t source = (source_row * texture.width + column) * texture.channels;
                const unsigned char red = texture.bytes[source];
                const unsigned char green = texture.channels == 1 ? red : texture.bytes[source + 1];
                const unsigned char blue = texture.channels == 1 ? red : texture.bytes[source + 2];
                packed[static_cast<std::size_t>(row) * texture.width + column] = make_uchar4(red, green, blue, 255);
            }
        }
        TextureResource resource;
        resource.width = texture.width;
        resource.height = texture.height;
        resource.fingerprint = texture.fingerprint;
        resource.map_type = texture.map_type;
        const cudaChannelFormatDesc channel = cudaCreateChannelDesc<uchar4>();
        check_cuda(cudaMallocArray(&resource.array, &channel, texture.width, texture.height), std::format("分配纹理数组（{}）", texture.id).c_str());
        check_cuda(cudaMemcpy2DToArray(resource.array, 0, 0, packed.data(), texture.width * sizeof(uchar4),
                                       texture.width * sizeof(uchar4), texture.height, cudaMemcpyHostToDevice),
                   std::format("上传纹理像素（{}）", texture.id).c_str());

        cudaResourceDesc resource_desc{};
        resource_desc.resType = cudaResourceTypeArray;
        resource_desc.res.array.array = resource.array;
        cudaTextureDesc texture_desc{};
        texture_desc.addressMode[0] = cudaAddressModeWrap;
        texture_desc.addressMode[1] = cudaAddressModeWrap;
        texture_desc.filterMode = cudaFilterModeLinear;
        texture_desc.readMode = cudaReadModeNormalizedFloat;
        texture_desc.normalizedCoords = 1;
        texture_desc.maxAnisotropy = 1;
        check_cuda(cudaCreateTextureObject(&resource.object, &resource_desc, &texture_desc, nullptr),
                   std::format("创建纹理对象（{}）", texture.id).c_str());
        return resource;
    }

    // ---- 逐帧：实例变化检测 + IAS 构建/更新 ----
    // 返回 IAS 是否执行了构建/更新（无变化跳过；相机与解析光永不进入 IAS）；
    // 执行时以 GPU 事件计 ias_update（与 P0 同口径：包住上传 + 构建）
    bool create_or_update_instances(
        const std::vector<InstanceInput>& instances,
        GpuTimer& timer,
        std::unordered_map<std::string, double>& timings
    ) {
        if (!instances.empty() && instances.size() == uploaded_instances.size()) {
            bool changed = false;
            for (std::size_t index = 0; index < instances.size(); ++index) {
                const InstanceInput& next = instances[index];
                const OptixInstance& current = uploaded_instances[index];
                const unsigned int expected_offset = (next.mesh * num_materials_ + next.material) * RAY_TYPE_COUNT;
                if (current.traversableHandle != mesh_gas_[next.mesh].handle
                    || current.sbtOffset != expected_offset
                    || !std::equal(next.transform.begin(), next.transform.end(), current.transform)) {
                    changed = true;
                    break;
                }
            }
            if (!changed) {
                return false;
            }
        }
        const bool topology_changed = instances.size() != uploaded_instances.size();
        assemble_instances(instances);
        timer.start(stream);
        build_ias(topology_changed ? OPTIX_BUILD_OPERATION_BUILD : OPTIX_BUILD_OPERATION_UPDATE);
        timings["ias_update"] = timer.stop(stream);
        return true;
    }

    void assemble_instances(const std::vector<InstanceInput>& instances) {
        uploaded_instances.assign(instances.size(), OptixInstance{});
        for (std::size_t index = 0; index < instances.size(); ++index) {
            const InstanceInput& source = instances[index];
            OptixInstance& instance = uploaded_instances[index];
            std::copy(source.transform.begin(), source.transform.end(), instance.transform);
            instance.instanceId = static_cast<unsigned int>(index);
            instance.sbtOffset = (source.mesh * num_materials_ + source.material) * RAY_TYPE_COUNT;
            instance.visibilityMask = 255;
            instance.flags = OPTIX_INSTANCE_FLAG_NONE;
            instance.traversableHandle = mesh_gas_[source.mesh].handle;
        }
    }

    void build_ias(OptixBuildOperation operation) {
        const std::size_t instance_bytes = uploaded_instances.size() * sizeof(OptixInstance);
        if (operation == OPTIX_BUILD_OPERATION_BUILD) {
            // 拓扑变化（实例数改变或首次）：显式释放重建，不复用旧缓冲
            if (d_instances) {
                check_cuda(cudaFree(reinterpret_cast<void*>(d_instances)), "释放旧 IAS instances");
                d_instances = 0;
            }
            if (d_ias_temp) {
                check_cuda(cudaFree(reinterpret_cast<void*>(d_ias_temp)), "释放旧 IAS 临时内存");
                d_ias_temp = 0;
            }
            if (d_ias_output) {
                check_cuda(cudaFree(reinterpret_cast<void*>(d_ias_output)), "释放旧 IAS 输出内存");
                d_ias_output = 0;
            }
            check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_instances), instance_bytes), "分配 IAS instances");
        }
        check_cuda(cudaMemcpyAsync(reinterpret_cast<void*>(d_instances), uploaded_instances.data(), instance_bytes, cudaMemcpyHostToDevice, stream), "上传 IAS instances");
        OptixBuildInput input{};
        input.type = OPTIX_BUILD_INPUT_TYPE_INSTANCES;
        input.instanceArray.instances = d_instances;
        input.instanceArray.numInstances = static_cast<unsigned int>(uploaded_instances.size());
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

    // ---- 档位资源（构造期一次分配，逐帧复用）----
    void allocate_frame_buffers() {
        const std::size_t input_bytes = static_cast<std::size_t>(width) * height * sizeof(float4);
        const std::size_t output_bytes = static_cast<std::size_t>(output_width) * output_height * sizeof(uchar3);
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_noisy), input_bytes), "分配 noisy buffer");
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_albedo), input_bytes), "分配 albedo buffer");
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_normal), input_bytes), "分配 normal buffer");
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_denoised), input_bytes), "分配 denoised buffer");
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_tone_mapped), input_bytes), "分配 tone mapped buffer");
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_bgr), output_bytes), "分配 BGR 输出 buffer");
        check_cuda(cudaMalloc(reinterpret_cast<void**>(&d_params), sizeof(FrameParams)), "分配 launch params");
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

    // ---- 逐帧参数上传（相机、主面光、腕部光、环境天空、缓冲/句柄）----
    void upload_frame(const FrameInput& frame) {
        FrameParams& params = launch_params;
        params.color = reinterpret_cast<float4*>(d_noisy);
        params.albedo = reinterpret_cast<float4*>(d_albedo);
        params.normal = reinterpret_cast<float4*>(d_normal);
        params.width = width;
        params.height = height;
        params.samples = samples;
        params.frame_index = frame_index++;
        params.max_depth = kMaxDepth;
        params.eye = to_float3(frame.camera.eye);
        params.camera_u = to_float3(frame.camera.u);
        params.camera_v = to_float3(frame.camera.v);
        params.camera_w = to_float3(frame.camera.w);
        params.key_light.corner = to_float3(frame.key_light.corner);
        params.key_light.edge_u = to_float3(frame.key_light.edge_u);
        params.key_light.edge_v = to_float3(frame.key_light.edge_v);
        params.key_light.normal = to_float3(frame.key_light.normal);
        params.key_light.emission = to_float3(frame.key_light.emission);
        params.wrist_position = to_float3(frame.wrist_position);
        params.wrist_emission = to_float3(frame.wrist_emission);
        params.wrist_on = frame.wrist_on ? 1u : 0u;
        params.environment_bottom = to_float3(frame.environment_bottom);
        params.environment_top = to_float3(frame.environment_top);
        params.traversable = ias_handle;
    }

    void validate_frame(const FrameInput& frame, std::size_t mesh_count, std::size_t material_count) {
        if (frame.instances.empty()) {
            throw std::invalid_argument("逐帧描述至少包含一个实例");
        }
        for (const InstanceInput& instance : frame.instances) {
            if (instance.mesh >= mesh_count) {
                throw std::invalid_argument(std::format("实例网格索引 {} 越界（静态网格数 {}）", instance.mesh, mesh_count));
            }
            if (instance.material >= material_count) {
                throw std::invalid_argument(std::format("实例材质索引 {} 越界（静态材质数 {}）", instance.material, material_count));
            }
            if (!finite12(instance.transform)) {
                throw std::invalid_argument("实例 transform 包含非有限浮点数");
            }
            // 纹理材质只能落在带 UV 的网格上（评审 M1：closest-hit 在 has_texture 时
            // 无条件解引用 texcoords——无 UV 组合显式拒绝，不静默无纹理也不 UB）
            if ((!material_texture_ids_[instance.material].empty()
                 || !material_roughness_texture_ids_[instance.material].empty()
                 || !material_normal_texture_ids_[instance.material].empty())
                && !mesh_has_uv_[instance.mesh]) {
                throw std::invalid_argument(std::format(
                    "实例把纹理材质 {} 用在无 UV 网格上（纹理采样需要网格提供 UV）",
                    material_texture_ids_[instance.material]));
            }
        }
        for (const auto* vector : {&frame.camera.eye, &frame.camera.u, &frame.camera.v, &frame.camera.w,
                                    &frame.key_light.corner, &frame.key_light.edge_u, &frame.key_light.edge_v,
                                    &frame.key_light.normal, &frame.key_light.emission,
                                    &frame.wrist_position, &frame.wrist_emission,
                                    &frame.environment_bottom, &frame.environment_top}) {
            if (!finite3(*vector)) {
                throw std::invalid_argument("逐帧描述的光照/相机/环境向量包含非有限浮点数");
            }
        }
        // 通光量（#1414）：结构校验（有限正数）——范围政策 [0.25,4.0] 由 src 侧
        // config.mount.validate_exposure 单一实现，native 不复制第二份量程
        if (!(std::isfinite(frame.exposure) && frame.exposure > 0.0f)) {
            throw std::invalid_argument("逐帧描述的曝光增益必须是非有限值以外的正数");
        }
        // 出图颗粒（#1419）：结构校验（有限非负）——范围政策 [0.0,0.05] 由 src 侧
        // config.mount.validate_grain 单一实现，native 不复制第二份量程
        if (!(std::isfinite(frame.grain) && frame.grain >= 0.0f)) {
            throw std::invalid_argument("逐帧描述的颗粒幅度必须是有限非负数");
        }
    }

    // 固定顺序：launch -> denoise -> Neutral tone mapping -> NIS/直出 BGR -> 回读
    RenderResult render(const FrameInput& frame) {
        if (closed) {
            throw std::runtime_error("NativeRenderer 已 close，不能再渲染（幂等关闭后须新建实例）");
        }
        if (!scene_ready) {
            throw std::runtime_error("必须先 prepare 静态场景，才能 render_frame");
        }
        // 已声明纹理必须已上传（#955：纹理材质不能用 diffuse 代替——缺像素直接报错）
        for (const auto& binding : texture_bindings_) {
            if (textures_.find(binding.first) == textures_.end()) {
                throw std::runtime_error(std::format("已声明纹理 {} 尚未上传像素，先 update_textures 再 render_frame", binding.first));
            }
        }
        // 多实例纪律：线程当前 context 可能被其他实例抢占，入口显式归位
        check_driver(cuCtxSetCurrent(cuda_context), "切换 CUDA context");
        validate_frame(frame, mesh_gas_.size(), num_materials_);
        const auto native_start = Clock::now();
        RenderResult result;
        result.pixels.resize(static_cast<std::size_t>(output_width) * output_height * 3);
        GpuTimer timer;
        // 发生纹理更新的帧带上 texture_upload 分段（一次性附带后清零；无更新帧不产生该键）
        if (pending_texture_ms_ > 0.0) {
            result.timings_ms["texture_upload"] = pending_texture_ms_;
            pending_texture_ms_ = 0.0;
        }
        // 材质 SBT patch 同理（#959）：发生材质热更新的帧带 material_update 分段
        if (pending_material_ms_ > 0.0) {
            result.timings_ms["material_update"] = pending_material_ms_;
            pending_material_ms_ = 0.0;
        }

        // 无实例变化时内部分支直接跳过（不产生 ias_update 计时段）
        create_or_update_instances(frame.instances, timer, result.timings_ms);

        upload_frame(frame);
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
        launch_neutral_tone_map(reinterpret_cast<float4*>(d_denoised), reinterpret_cast<float4*>(d_tone_mapped), width, height, stream, frame.exposure);
        result.timings_ms["tone_map"] = timer.stop(stream);

        timer.start(stream);
        if (width == output_width && height == output_height) {
            launch_bgr_output(reinterpret_cast<float4*>(d_tone_mapped), reinterpret_cast<uchar3*>(d_bgr), width, height, stream, frame.grain);
        } else {
            launch_nis_scaler(reinterpret_cast<float4*>(d_tone_mapped), reinterpret_cast<uchar3*>(d_bgr),
                              width, height, output_width, output_height, stream, frame.grain);
        }
        result.timings_ms["scale_or_bgr"] = timer.stop(stream);

        timer.start(stream);
        check_cuda(cudaMemcpyAsync(result.pixels.data(), reinterpret_cast<void*>(d_bgr), result.pixels.size(), cudaMemcpyDeviceToHost, stream), "回读主机 BGR 像素");
        result.timings_ms["readback"] = timer.stop(stream);
        result.timings_ms["native_wall"] = elapsed_ms(native_start);
        return result;
    }

    void close() {
        if (closed) {
            return;
        }
        if (cuda_context) {
            check_driver(cuCtxSetCurrent(cuda_context), "切换 CUDA context");
        }
        closed = true;
        cleanup();
    }

    // 释放静态场景资源（re-prepare 前调用；档位资源保留复用）
    void release_scene() noexcept {
        if (cuda_context) cuCtxSetCurrent(cuda_context);
        for (Gas& gas : mesh_gas_) {
            if (gas.vertices) cudaFree(reinterpret_cast<void*>(gas.vertices));
            if (gas.texcoords) cudaFree(reinterpret_cast<void*>(gas.texcoords));
            if (gas.output) cudaFree(reinterpret_cast<void*>(gas.output));
        }
        mesh_gas_.clear();
        textures_.clear();        // RAII：逐个 destroy texture object → free array
        texture_bindings_.clear();
        texture_roles_.clear();
        mesh_has_uv_.clear();
        material_texture_ids_.clear();
        material_roughness_texture_ids_.clear();
        material_normal_texture_ids_.clear();
        hit_records_.clear();
        pending_texture_ms_ = 0.0;
        pending_material_ms_ = 0.0;
        if (d_raygen_record) {
            cudaFree(reinterpret_cast<void*>(d_raygen_record));
            d_raygen_record = 0;
        }
        if (d_miss_records) {
            cudaFree(reinterpret_cast<void*>(d_miss_records));
            d_miss_records = 0;
        }
        if (d_hit_records) {
            cudaFree(reinterpret_cast<void*>(d_hit_records));
            d_hit_records = 0;
        }
        if (d_instances) {
            cudaFree(reinterpret_cast<void*>(d_instances));
            d_instances = 0;
        }
        if (d_ias_temp) {
            cudaFree(reinterpret_cast<void*>(d_ias_temp));
            d_ias_temp = 0;
        }
        if (d_ias_output) {
            cudaFree(reinterpret_cast<void*>(d_ias_output));
            d_ias_output = 0;
        }
        uploaded_instances.clear();
        ias_handle = 0;
        scene_ready = false;
        num_materials_ = 0;
    }

    // 完整释放（析构/close；handle 清零保证幂等）
    void cleanup() noexcept {
        if (!cuda_context) {
            return;
        }
        cuCtxSetCurrent(cuda_context);
        release_scene();
        if (denoiser) optixDenoiserDestroy(denoiser);
        denoiser = nullptr;
        if (pipeline) optixPipelineDestroy(pipeline);
        pipeline = nullptr;
        if (raygen_group) optixProgramGroupDestroy(raygen_group);
        raygen_group = nullptr;
        for (auto group : miss_groups) {
            if (group) optixProgramGroupDestroy(group);
        }
        miss_groups = {};
        for (auto group : hit_groups) {
            if (group) optixProgramGroupDestroy(group);
        }
        hit_groups = {};
        if (module) optixModuleDestroy(module);
        module = nullptr;
        const std::array<CUdeviceptr, 9> allocations{
            d_denoiser_state, d_denoiser_scratch, d_noisy, d_albedo, d_normal,
            d_denoised, d_tone_mapped, d_bgr, d_params,
        };
        for (CUdeviceptr allocation : allocations) {
            if (allocation) cudaFree(reinterpret_cast<void*>(allocation));
        }
        d_denoiser_state = 0;
        d_denoiser_scratch = 0;
        d_noisy = 0;
        d_albedo = 0;
        d_normal = 0;
        d_denoised = 0;
        d_tone_mapped = 0;
        d_bgr = 0;
        d_params = 0;
        if (optix_context) optixDeviceContextDestroy(optix_context);
        optix_context = nullptr;
        if (stream) cudaStreamDestroy(stream);
        stream = nullptr;
        cuCtxDestroy(cuda_context);
        cuda_context = nullptr;
    }

    std::unordered_map<std::string, std::string> environment() const {
        int runtime_version = 0;
        int driver_version = 0;
        cudaRuntimeGetVersion(&runtime_version);
        cudaDriverGetVersion(&driver_version);
        char device_name[256]{};
        if (cuda_context) {
            cuDeviceGetName(device_name, sizeof(device_name), device);
        }
        return {
            {"gpu", device_name},
            {"cuda_runtime", cuda_version_text(runtime_version)},
            {"cuda_driver_api", cuda_version_text(driver_version)},
            {"optix", optix_version_text()},
            {"cuda_architecture", "sm_120"},
            {"msvc", msvc_version_text()},
            {"nis", "NVIDIAImageScaling v1.0.3 CUDA 语义移植"},
        };
    }

    unsigned int width;
    unsigned int height;
    unsigned int output_width;
    unsigned int output_height;
    unsigned int samples;
    bool scene_ready{false};
    bool closed{false};
    unsigned int num_materials_{0};
    unsigned int frame_index{};
    CUdevice device{};
    CUcontext cuda_context{};
    cudaStream_t stream{};
    OptixDeviceContext optix_context{};
    std::vector<Gas> mesh_gas_;
    std::vector<OptixInstance> uploaded_instances;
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
    std::vector<HitRecord> hit_records_;                                  // SBT host 副本（#955 纹理 patch）
    std::unordered_map<std::string, std::vector<std::size_t>> texture_bindings_;  // texture_id → radiance record 索引（仅带 UV 网格）
    std::unordered_map<std::string, std::string> texture_roles_;                 // texture_id → albedo/roughness/normal
    std::unordered_map<std::string, TextureResource> textures_;          // 已上传纹理（RAII）
    std::vector<bool> mesh_has_uv_;                                       // 网格是否带 UV（实例级纹理校验）
    std::vector<std::string> material_texture_ids_;                       // 材质索引 → 绑定的 texture_id（空串=无）
    std::vector<std::string> material_roughness_texture_ids_;
    std::vector<std::string> material_normal_texture_ids_;
    double pending_texture_ms_{0.0};                                      // 累计待附到下一帧 timings 的纹理更新耗时
    double pending_material_ms_{0.0};                                     // 同上：材质 SBT patch（#959）
    CUdeviceptr d_noisy{};
    CUdeviceptr d_albedo{};
    CUdeviceptr d_normal{};
    CUdeviceptr d_denoised{};
    CUdeviceptr d_tone_mapped{};
    CUdeviceptr d_bgr{};
    CUdeviceptr d_params{};
    OptixDenoiser denoiser{};
    OptixDenoiserSizes denoiser_sizes{};
    CUdeviceptr d_denoiser_state{};
    CUdeviceptr d_denoiser_scratch{};
    std::size_t denoiser_scratch_size{};
    FrameParams launch_params{};
    std::unordered_map<std::string, double> cold;
};

NativeRenderer::NativeRenderer(unsigned int width, unsigned int height, unsigned int output_width, unsigned int output_height, unsigned int samples)
    : impl_(std::make_unique<Impl>(width, height, output_width, output_height, samples)) {}

NativeRenderer::~NativeRenderer() = default;

void NativeRenderer::prepare(const std::vector<MeshInput>& meshes, const std::vector<MaterialInput>& materials) {
    impl_->prepare(meshes, materials);
}

RenderResult NativeRenderer::render_frame(const FrameInput& frame) {
    return impl_->render(frame);
}

void NativeRenderer::update_textures(const std::vector<TextureInput>& textures) {
    impl_->update_textures(textures);
}

void NativeRenderer::update_materials(const std::vector<MaterialInput>& materials) {
    impl_->update_materials(materials);
}

void NativeRenderer::close() {
    impl_->close();
}

std::unordered_map<std::string, double> NativeRenderer::cold_start_timings() const {
    return impl_->cold;
}

std::unordered_map<std::string, std::string> NativeRenderer::environment() const {
    return impl_->environment();
}

unsigned int NativeRenderer::output_width() const {
    return impl_->output_width;
}

unsigned int NativeRenderer::output_height() const {
    return impl_->output_height;
}
