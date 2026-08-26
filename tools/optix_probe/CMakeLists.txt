cmake_minimum_required(VERSION 3.28)
# CUDA 12.9 的版本门尚未声明支持本机 VS 2026；该探针显式接受 nvcc 提供的继续编译开关。
set(CMAKE_CUDA_FLAGS_INIT "${CMAKE_CUDA_FLAGS_INIT} -allow-unsupported-compiler")
project(embodied_optix_probe LANGUAGES CXX CUDA)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CUDA_STANDARD 20)
set(CMAKE_CUDA_STANDARD_REQUIRED ON)
set(CMAKE_CUDA_ARCHITECTURES 120)

find_package(Python REQUIRED COMPONENTS Interpreter Development.Module)
find_package(pybind11 CONFIG REQUIRED)
find_package(CUDAToolkit 12.9 REQUIRED)

set(OPTIX_ROOT "" CACHE PATH "OptiX SDK 根目录；也可通过同名环境变量提供")
if(NOT OPTIX_ROOT AND DEFINED ENV{OPTIX_ROOT})
  file(TO_CMAKE_PATH "$ENV{OPTIX_ROOT}" OPTIX_ROOT)
endif()
if(NOT OPTIX_ROOT)
  message(FATAL_ERROR "必须通过 OPTIX_ROOT 环境变量或 -DOPTIX_ROOT=<路径> 指定 OptiX SDK 9.1.0")
endif()
if(NOT EXISTS "${OPTIX_ROOT}/include/optix.h")
  message(FATAL_ERROR "未找到 OptiX SDK 9.1.0：${OPTIX_ROOT}")
endif()

set(DEVICE_PTX "${CMAKE_CURRENT_BINARY_DIR}/device_programs.ptx")
set(DEVICE_PTX_HEADER "${CMAKE_CURRENT_BINARY_DIR}/device_programs_ptx.h")
add_custom_command(
  OUTPUT "${DEVICE_PTX}"
  COMMAND "${CMAKE_CUDA_COMPILER}" --ptx
          "${CMAKE_CURRENT_SOURCE_DIR}/native/device_programs.cu"
          -o "${DEVICE_PTX}"
          --std=c++20
          --gpu-architecture=compute_120
          -allow-unsupported-compiler
          --use_fast_math
          -I"${OPTIX_ROOT}/include"
          -I"${CMAKE_CURRENT_SOURCE_DIR}/native"
  DEPENDS native/device_programs.cu native/shared.h
  VERBATIM
)
add_custom_command(
  OUTPUT "${DEVICE_PTX_HEADER}"
  COMMAND "${CMAKE_COMMAND}"
          -DINPUT=${DEVICE_PTX}
          -DOUTPUT=${DEVICE_PTX_HEADER}
          -P "${CMAKE_CURRENT_SOURCE_DIR}/cmake/embed_ptx.cmake"
  DEPENDS "${DEVICE_PTX}" cmake/embed_ptx.cmake
  VERBATIM
)
add_custom_target(optix_probe_ptx DEPENDS "${DEVICE_PTX_HEADER}")

pybind11_add_module(_native MODULE NO_EXTRAS
  native/bindings.cpp
  native/renderer.cpp
  native/postprocess.cu
  "${DEVICE_PTX_HEADER}"
)
add_dependencies(_native optix_probe_ptx)
target_include_directories(_native PRIVATE
  "${OPTIX_ROOT}/include"
  "${CMAKE_CURRENT_SOURCE_DIR}/native"
  "${CMAKE_CURRENT_SOURCE_DIR}/third_party/nis"
  "${CMAKE_CURRENT_BINARY_DIR}"
)
target_compile_definitions(_native PRIVATE NOMINMAX WIN32_LEAN_AND_MEAN)
target_compile_options(_native PRIVATE
  $<$<COMPILE_LANGUAGE:CXX>:/W4 /EHsc /utf-8 /wd4324>
  $<$<COMPILE_LANGUAGE:CUDA>:--use_fast_math --extended-lambda -Xcompiler=/utf-8>
)
target_link_libraries(_native PRIVATE CUDA::cudart CUDA::cuda_driver)
set_target_properties(_native PROPERTIES CUDA_SEPARABLE_COMPILATION ON)

install(TARGETS _native LIBRARY DESTINATION optix_probe RUNTIME DESTINATION optix_probe)
