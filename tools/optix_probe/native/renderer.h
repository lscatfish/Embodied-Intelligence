#pragma once

#include <memory>
#include <string>
#include <unordered_map>
#include <vector>

struct RenderResult {
    std::vector<unsigned char> pixels;
    std::unordered_map<std::string, double> timings_ms;
};
class OptixProbeRenderer {
public:
    OptixProbeRenderer(
        unsigned int width,
        unsigned int height,
        unsigned int output_width,
        unsigned int output_height,
        unsigned int samples
    );
    ~OptixProbeRenderer();

    OptixProbeRenderer(const OptixProbeRenderer&) = delete;
    OptixProbeRenderer& operator=(const OptixProbeRenderer&) = delete;

    RenderResult render_frame(float camera_phase, bool move_instance);
    std::unordered_map<std::string, double> cold_start_timings_ms() const;
    std::unordered_map<std::string, std::string> environment() const;

    unsigned int output_width() const;
    unsigned int output_height() const;

private:
    class Impl;
    std::unique_ptr<Impl> impl_;
};
