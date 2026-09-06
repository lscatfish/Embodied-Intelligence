// pybind 绑定（#924）。边界纪律：只公开 NativeRenderer 与模块级 probe_runtime；
// 不绑定内部 desc struct（Python 侧 simulator_optix.desc 值对象负责结构校验，
// 此处仅做轻量类型转换 + 边界校验后交给 renderer.h 的输入结构）。
// prepare/render_frame/close 在调用前后释放 GIL。

#include "renderer.h"

#include <cstring>
#include <format>
#include <memory>
#include <stdexcept>
#include <utility>
#include <vector>

#include <pybind11/numpy.h>
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

namespace py = pybind11;

namespace {

std::vector<MeshInput> parse_meshes(
    const std::vector<std::tuple<std::string, std::vector<float>, std::vector<float>>>& meshes) {
    std::vector<MeshInput> result;
    result.reserve(meshes.size());
    for (const auto& [id, vertices, texcoords] : meshes) {
        result.push_back(MeshInput{id, vertices, texcoords});
    }
    return result;
}

// 材质元组 = (id, diffuse, albedo_id, roughness_id, normal_id, PBR 四参数)
using MaterialTuple = std::tuple<std::string, std::array<float, 3>, std::string, std::string, std::string, float, float, float, float, float, float>;

std::vector<MaterialInput> parse_materials(const std::vector<MaterialTuple>& materials) {
    std::vector<MaterialInput> result;
    result.reserve(materials.size());
    for (const auto& [id, diffuse, texture_id, roughness_id, normal_id, metalness, roughness, clearcoat, clearcoat_roughness, repeat_u, repeat_v] : materials) {
        result.push_back(MaterialInput{id, diffuse, texture_id, roughness_id, normal_id, metalness, roughness, clearcoat, clearcoat_roughness, repeat_u, repeat_v});
    }
    return result;
}

}  // 命名空间

PYBIND11_MODULE(_native, module) {
    module.doc() = "simulator_optix native 扩展（#924 / ADR 0025：OptiX sm_120 生产渲染内核）";

    // 模块级能力探测：只做 driver/runtime/GPU 架构检查，结构化返回，不创建隐藏全局 renderer
    module.def(
        "probe_runtime",
        [] {
            RuntimeProbe probe;
            {
                py::gil_scoped_release release;
                probe = probe_runtime();
            }
            py::dict result;
            result["available"] = probe.available;
            result["gpu"] = probe.gpu;
            result["cuda_runtime"] = probe.cuda_runtime;
            result["cuda_driver_api"] = probe.cuda_driver_api;
            result["compute_capability"] = probe.compute_capability;
            result["optix"] = probe.optix;
            result["reason"] = probe.reason;
            return result;
        },
        "探测 CUDA driver/runtime 与 GPU 架构能力（仅认证 sm_120）"
    );

    py::class_<NativeRenderer>(module, "NativeRenderer")
        .def(
            py::init<unsigned int, unsigned int, unsigned int, unsigned int, unsigned int>(),
            py::arg("width"),
            py::arg("height"),
            py::arg("output_width"),
            py::arg("output_height"),
            py::arg("samples")
        )
        .def(
            "prepare",
            [](NativeRenderer& renderer,
               const std::vector<std::tuple<std::string, std::vector<float>, std::vector<float>>>& meshes,
               const std::vector<MaterialTuple>& materials) {
                py::gil_scoped_release release;
                renderer.prepare(parse_meshes(meshes), parse_materials(materials));
            },
            py::arg("meshes"),
            py::arg("materials"),
            "构建唯一网格 GAS 与材质 SBT（静态场景，可重复调用替换场景）"
        )
        .def(
            "update_materials",
            [](NativeRenderer& renderer, const std::vector<MaterialTuple>& materials) {
                py::gil_scoped_release release;
                renderer.update_materials(parse_materials(materials));
            },
            py::arg("materials"),
            "材质参数增量热更新（#959：只 patch 变化材质的 SBT 数值字段，不重建 GAS/IAS）"
        )
        .def(
            "update_textures",
            [](NativeRenderer& renderer,
               const std::vector<std::tuple<std::string, unsigned int, unsigned int, py::bytes, unsigned int, std::string, std::string, std::string, std::string>>& textures) {
                // GIL 纪律：持 GIL 完成 bytes → std::vector 的生命周期拷贝，释放
                // GIL 后 native 只持自有内存（不持悬空 Python 指针）
                std::vector<TextureInput> inputs;
                inputs.reserve(textures.size());
                for (const auto& [id, width, height, bytes, channels, encoding, color_space, map_type, fingerprint] : textures) {
                    const char* data = PYBIND11_BYTES_AS_STRING(bytes.ptr());
                    const py::ssize_t size = PYBIND11_BYTES_SIZE(bytes.ptr());
                    if (data == nullptr) {
                        throw std::invalid_argument(std::format("纹理 {} 的 bytes 无法读取为字节串", id));
                    }
                    std::vector<unsigned char> pixels(static_cast<std::size_t>(size));
                    std::memcpy(pixels.data(), data, static_cast<std::size_t>(size));
                    inputs.push_back(TextureInput{id, width, height, std::move(pixels), channels, encoding, color_space, map_type, fingerprint});
                }
                py::gil_scoped_release release;
                renderer.update_textures(inputs);
            },
            py::arg("textures"),
            "增量同步纹理像素（RGB8 → CUDA array → texture object → SBT patch，指纹不变零上传）"
        )
        .def(
            "render_frame",
            [](NativeRenderer& renderer,
               const std::vector<std::tuple<unsigned int, unsigned int, std::array<float, 12>>>& instances,
               const std::array<float, 3>& camera_eye,
               const std::array<float, 3>& camera_u,
               const std::array<float, 3>& camera_v,
               const std::array<float, 3>& camera_w,
               const std::array<float, 3>& key_corner,
               const std::array<float, 3>& key_edge_u,
               const std::array<float, 3>& key_edge_v,
               const std::array<float, 3>& key_normal,
               const std::array<float, 3>& key_emission,
               const std::array<float, 3>& wrist_position,
               const std::array<float, 3>& wrist_emission,
               bool wrist_on,
               const std::array<float, 3>& environment_bottom,
               const std::array<float, 3>& environment_top,
               float exposure,
               float grain) {
                FrameInput frame;
                frame.instances.reserve(instances.size());
                for (const auto& [mesh, material, transform] : instances) {
                    frame.instances.push_back(InstanceInput{mesh, material, transform});
                }
                frame.camera = CameraInput{camera_eye, camera_u, camera_v, camera_w};
                frame.key_light = AreaLightInput{key_corner, key_edge_u, key_edge_v, key_normal, key_emission};
                frame.wrist_position = wrist_position;
                frame.wrist_emission = wrist_emission;
                frame.wrist_on = wrist_on;
                frame.environment_bottom = environment_bottom;
                frame.environment_top = environment_top;
                frame.exposure = exposure;
                frame.grain = grain;

                RenderResult result;
                {
                    py::gil_scoped_release release;
                    result = renderer.render_frame(frame);
                }
                const py::ssize_t height = renderer.output_height();
                const py::ssize_t width = renderer.output_width();
                py::array_t<unsigned char> pixels({height, width, py::ssize_t{3}});
                std::memcpy(pixels.mutable_data(), result.pixels.data(), result.pixels.size());
                return py::make_tuple(std::move(pixels), std::move(result.timings_ms));
            },
            py::arg("instances"),
            py::arg("camera_eye"),
            py::arg("camera_u"),
            py::arg("camera_v"),
            py::arg("camera_w"),
            py::arg("key_corner"),
            py::arg("key_edge_u"),
            py::arg("key_edge_v"),
            py::arg("key_normal"),
            py::arg("key_emission"),
            py::arg("wrist_position"),
            py::arg("wrist_emission"),
            py::arg("wrist_on"),
            py::arg("environment_bottom"),
            py::arg("environment_top"),
            py::arg("exposure") = 1.0f,
            py::arg("grain") = 0.0f,
            "渲染一帧：实例 IAS 变化检测 + launch + 降噪 + tone mapping（含曝光增益，Neutral 曲线前乘） + NIS/直出 BGR（含出图颗粒，tone map 后线性域加噪）"
        )
        .def(
            "close",
            [](NativeRenderer& renderer) {
                py::gil_scoped_release release;
                renderer.close();
            },
            "幂等关闭；close 后 prepare/render_frame 明确报错"
        )
        .def("cold_start_timings", &NativeRenderer::cold_start_timings)
        .def("environment", &NativeRenderer::environment)
        .def_property_readonly("output_width", &NativeRenderer::output_width)
        .def_property_readonly("output_height", &NativeRenderer::output_height);
}
