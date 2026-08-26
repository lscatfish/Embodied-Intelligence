#include "renderer.h"

#include <cstring>
#include <memory>

#include <pybind11/numpy.h>
#include <pybind11/pybind11.h>
#include <pybind11/stl.h>

namespace py = pybind11;

PYBIND11_MODULE(_native, module) {
    module.doc() = "#914 OptiX 离屏性能探针";

    py::class_<OptixProbeRenderer>(module, "OptixProbeRenderer")
        .def(
            py::init<unsigned int, unsigned int, unsigned int, unsigned int, unsigned int>(),
            py::arg("width"),
            py::arg("height"),
            py::arg("output_width") = 3072,
            py::arg("output_height") = 2048,
            py::arg("samples") = 16
        )
        .def(
            "render_frame",
            [](OptixProbeRenderer& renderer, float camera_phase, bool move_instance) {
                RenderResult result;
                {
                    py::gil_scoped_release release;
                    result = renderer.render_frame(camera_phase, move_instance);
                }
                const py::ssize_t height = renderer.output_height();
                const py::ssize_t width = renderer.output_width();
                py::array_t<unsigned char> pixels({height, width, py::ssize_t{3}});
                std::memcpy(pixels.mutable_data(), result.pixels.data(), result.pixels.size());
                return py::make_tuple(std::move(pixels), std::move(result.timings_ms));
            },
            py::arg("camera_phase") = 0.0f,
            py::arg("move_instance") = false
        )
        .def("cold_start_timings", &OptixProbeRenderer::cold_start_timings_ms)
        .def("environment", &OptixProbeRenderer::environment)
        .def_property_readonly("output_width", &OptixProbeRenderer::output_width)
        .def_property_readonly("output_height", &OptixProbeRenderer::output_height);
}
