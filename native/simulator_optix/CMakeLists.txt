cmake_minimum_required(VERSION 3.28)

# CUDA 12.9 的版本门尚未声明支持 VS2026：编译器探测阶段（project() 内的
# host_config.h 检查）就需要 -allow-unsupported-compiler，事后 add_compile_options
# 来不及——必须在 project() 之前经 CMAKE_CUDA_FLAGS_INIT 预置（P0 同法）。
# 对官方支持表内的 MSVC 版本该旗标无副作用；版本范围闸在 project() 之后强制。
set(CMAKE_CUDA_FLAGS_INIT "${CMAKE_CUDA_FLAGS_INIT} -allow-unsupported-compiler")
project(embodied_simulator_optix LANGUAGES CXX CUDA)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CUDA_STANDARD 20)
set(CMAKE_CUDA_STANDARD_REQUIRED ON)
# sm_120 唯一认证架构（ADR 0025：不声明支持其他架构）；设备程序按 compute_120 PTX 嵌入
set(CMAKE_CUDA_ARCHITECTURES 120)
# CUDA runtime 静态链接进 wheel：运行期不查 CUDA_PATH、不依赖 cudart64_12.dll
set(CMAKE_CUDA_RUNTIME_LIBRARY Static)

if(NOT CMAKE_GENERATOR STREQUAL "Ninja")
  message(FATAL_ERROR "本工程只支持 Ninja 生成器（当前 ${CMAKE_GENERATOR}）；构建由 scikit-build-core 固定传入 -GNinja")
endif()

# MSVC 版本闸（#924）：19.50.x 项目实测可用（CUDA 12.9 未官方认证，上方已自动附加
# -allow-unsupported-compiler）；高于实测范围直接失败，不放宽到未验证版本。
# 低于 19.50 在 CUDA 12.9 官方支持表内，正常构建。
if(MSVC_VERSION GREATER_EQUAL 1960)
  message(FATAL_ERROR
    "MSVC ${MSVC_VERSION} 高于已实测范围（19.50.x），CUDA 12.9 构建未认证；"
    "不放宽 -allow-unsupported-compiler 到未验证版本（#924 非目标）")
elseif(MSVC_VERSION GREATER_EQUAL 1950)
  message(WARNING
    "MSVC ${MSVC_VERSION}（VS2026）超出 CUDA 12.9 官方支持表；"
    "项目实测 19.50.x 可用（非 NVIDIA 官方认证），已自动附加 -allow-unsupported-compiler")
endif()

find_package(Python REQUIRED COMPONENTS Interpreter Development.Module)
find_package(pybind11 CONFIG REQUIRED)
find_package(CUDAToolkit 12.9 EXACT REQUIRED)
list(APPEND CMAKE_MODULE_PATH "${CMAKE_CURRENT_SOURCE_DIR}/cmake")
find_package(OptiX 9.1 EXACT REQUIRED)

# ---- 设备程序 PTX（compute_120，嵌入为 C++ 头）----
set(DEVICE_PTX "${CMAKE_CURRENT_BINARY_DIR}/device_programs.ptx")
set(DEVICE_PTX_HEADER "${CMAKE_CURRENT_BINARY_DIR}/device_programs_ptx.h")
add_custom_command(
  OUTPUT "${DEVICE_PTX}"
  COMMAND "${CMAKE_CUDA_COMPILER}" --ptx
          "${CMAKE_CURRENT_SOURCE_DIR}/cuda/device_programs.cu"
          -o "${DEVICE_PTX}"
          --std=c++20
          --gpu-architecture=compute_120
          --use_fast_math
          -allow-unsupported-compiler
          # 源码含 UTF-8 中文注释：cl 默认按系统代码页（GBK）解析会撕裂注释（C4819）
          -Xcompiler=/utf-8
          -I"${OptiX_INCLUDE_DIRS}"
          -I"${CMAKE_CURRENT_SOURCE_DIR}/include"
  DEPENDS cuda/device_programs.cu include/shared.h
  VERBATIM
)
add_custom_command(
  OUTPUT "${DEVICE_PTX_HEADER}"
  COMMAND "${CMAKE_COMMAND}"
          -DINPUT=${DEVICE_PTX}
          -DOUTPUT=${DEVICE_PTX_HEADER}
          -DSYMBOL=OPTIX_DEVICE_PTX
          -P "${CMAKE_CURRENT_SOURCE_DIR}/cmake/embed_ptx.cmake"
  DEPENDS "${DEVICE_PTX}" cmake/embed_ptx.cmake
  VERBATIM
)
add_custom_target(simulator_optix_ptx DEPENDS "${DEVICE_PTX_HEADER}")

# ---- Python 扩展模块 simulator_optix._native ----
pybind11_add_module(_native MODULE NO_EXTRAS
  cpp/bindings.cpp
  cpp/renderer.cpp
  cuda/postprocess.cu
  "${DEVICE_PTX_HEADER}"
)
add_dependencies(_native simulator_optix_ptx)
target_include_directories(_native PRIVATE
  "${CMAKE_CURRENT_SOURCE_DIR}/cpp"
  "${CMAKE_CURRENT_SOURCE_DIR}/cuda"
  "${CMAKE_CURRENT_SOURCE_DIR}/include"
  "${CMAKE_CURRENT_SOURCE_DIR}/third_party/nis"
  "${CMAKE_CURRENT_BINARY_DIR}"
)
target_compile_definitions(_native PRIVATE NOMINMAX WIN32_LEAN_AND_MEAN)
target_compile_options(_native PRIVATE
  $<$<COMPILE_LANGUAGE:CXX>:/W4 /EHsc /utf-8 /wd4324>
  $<$<COMPILE_LANGUAGE:CUDA>:--use_fast_math --extended-lambda -Xcompiler=/utf-8>
)
target_link_libraries(_native PRIVATE
  CUDA::cudart_static
  CUDA::cuda_driver
  OptiX::Headers
)
set_target_properties(_native PROPERTIES CUDA_SEPARABLE_COMPILATION ON)

install(TARGETS _native LIBRARY DESTINATION simulator_optix RUNTIME DESTINATION simulator_optix)
