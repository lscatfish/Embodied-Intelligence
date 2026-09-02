# FindOptiX.cmake —— 定位 OptiX SDK（#924：#909 PR-B 生产 wheel 构建链）
#
# 查找顺序（显式指定优先，失败不回退）：
#   1. cache 变量 OPTIX_ROOT
#   2. 环境变量 OPTIX_ROOT
#   3. Windows 卸载注册表：枚举 OptiX SDK 项、按 DisplayVersion 匹配请求版本，
#      从 UninstallString 父目录推根（标准安装自动发现，无需手工设置环境变量）
#   4. find_path(optix.h)（尊重 CMAKE_PREFIX_PATH）
#
# 显式 cache/env 路径存在但缺少 include/optix.h 时直接失败，不继续自动发现。
# 版本以 optix.h 的 OPTIX_VERSION 宏为准（精确校验交给 find_package 的 EXACT）。
# 导出：OptiX_FOUND / OptiX_VERSION / OptiX_INCLUDE_DIRS 与 imported interface
# 目标 OptiX::Headers。不扫描磁盘、不写死 ProgramData 路径。

# ---- 1/2. 显式根（cache → env；空值视为未设置）----
set(_optix_explicit_roots "")
if(OPTIX_ROOT)
  list(APPEND _optix_explicit_roots "${OPTIX_ROOT}")
endif()
if(DEFINED ENV{OPTIX_ROOT} AND NOT "$ENV{OPTIX_ROOT}" STREQUAL "")
  file(TO_CMAKE_PATH "$ENV{OPTIX_ROOT}" _optix_env_root)
  list(APPEND _optix_explicit_roots "${_optix_env_root}")
endif()

foreach(_root IN LISTS _optix_explicit_roots)
  if(NOT EXISTS "${_root}/include/optix.h")
    message(FATAL_ERROR
      "OPTIX_ROOT 显式指定为 ${_root}，但缺少 include/optix.h；"
      "请指向 OptiX SDK 安装根目录（显式路径无效时不继续自动发现）")
  endif()
  set(OptiX_INCLUDE_DIRS "${_root}/include")
  message(STATUS "OptiX：使用显式 OPTIX_ROOT = ${_root}")
  break()
endforeach()

# ---- 3. Windows 卸载注册表自动发现（标准安装，零环境变量）----
if(WIN32 AND NOT OptiX_INCLUDE_DIRS)
  set(_optix_reg_root "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall")
  execute_process(
    COMMAND reg query "${_optix_reg_root}"
    RESULT_VARIABLE _optix_reg_result
    OUTPUT_VARIABLE _optix_reg_output
    ERROR_QUIET
  )
  if(_optix_reg_result EQUAL 0)
    string(REPLACE "\r" "" _optix_reg_output "${_optix_reg_output}")
    string(REGEX MATCHALL "HKEY_LOCAL_MACHINE[^\n]+\\\\Uninstall\\\\[^\n]+"
           _optix_reg_keys "${_optix_reg_output}")
    set(_optix_requested_prefix "")
    if(OptiX_FIND_VERSION)
      set(_optix_requested_prefix "${OptiX_FIND_VERSION_MAJOR}.${OptiX_FIND_VERSION_MINOR}")
    endif()
    foreach(_key IN LISTS _optix_reg_keys)
      # 只对名字含 OptiX 的项取值，避免对整个卸载表逐项查询（POSIX 正则无 (?i)，先小写化）
      string(TOLOWER "${_key}" _optix_key_lower)
      if(NOT _optix_key_lower MATCHES "optix")
        continue()
      endif()
      execute_process(
        COMMAND reg query "${_key}" /v DisplayVersion
        RESULT_VARIABLE _optix_ver_result
        OUTPUT_VARIABLE _optix_ver_output
        ERROR_QUIET
      )
      if(NOT _optix_ver_result EQUAL 0)
        continue()
      endif()
      string(REPLACE "\r" "" _optix_ver_output "${_optix_ver_output}")
      if(NOT _optix_ver_output MATCHES "DisplayVersion +REG_SZ +([0-9.]+)")
        continue()
      endif()
      set(_optix_registry_version "${CMAKE_MATCH_1}")
      if(_optix_requested_prefix AND NOT _optix_registry_version MATCHES "^${_optix_requested_prefix}")
        continue()
      endif()
      execute_process(
        COMMAND reg query "${_key}" /v UninstallString
        RESULT_VARIABLE _optix_un_result
        OUTPUT_VARIABLE _optix_un_output
        ERROR_QUIET
      )
      if(NOT _optix_un_result EQUAL 0)
        continue()
      endif()
      string(REPLACE "\r" "" _optix_un_output "${_optix_un_output}")
      # 先取含 UninstallString 的行，再从行内捕获路径（避免跨行吞并）
      string(REGEX MATCH "UninstallString[^\n]*" _optix_un_line "${_optix_un_output}")
      if(NOT _optix_un_line MATCHES "REG_SZ +\"?([^\n\"]+)")
        continue()
      endif()
      get_filename_component(_optix_root "${CMAKE_MATCH_1}" DIRECTORY)
      if(EXISTS "${_optix_root}/include/optix.h")
        set(OptiX_INCLUDE_DIRS "${_optix_root}/include")
        message(STATUS "OptiX：注册表自动发现 SDK ${_optix_registry_version}（${_optix_root}）")
        break()
      endif()
    endforeach()
  endif()
endif()

# ---- 4. CMAKE_PREFIX_PATH 常规查找 ----
if(NOT OptiX_INCLUDE_DIRS)
  find_path(OptiX_INCLUDE_DIRS NAMES optix.h)
endif()

# ---- 版本宏读取（唯一权威：optix.h 的 OPTIX_VERSION）----
if(OptiX_INCLUDE_DIRS)
  file(READ "${OptiX_INCLUDE_DIRS}/optix.h" _optix_header)
  string(REGEX MATCH "#define OPTIX_VERSION +([0-9]+)" _optix_version_match "${_optix_header}")
  if(NOT _optix_version_match)
    message(FATAL_ERROR "无法从 ${OptiX_INCLUDE_DIRS}/optix.h 解析 OPTIX_VERSION 宏")
  endif()
  math(EXPR _optix_major "${CMAKE_MATCH_1} / 10000")
  math(EXPR _optix_minor "(${CMAKE_MATCH_1} % 10000) / 100")
  math(EXPR _optix_patch "${CMAKE_MATCH_1} % 100")
  set(OptiX_VERSION "${_optix_major}.${_optix_minor}.${_optix_patch}")
endif()

include(FindPackageHandleStandardArgs)
find_package_handle_standard_args(OptiX
  REQUIRED_VARS OptiX_INCLUDE_DIRS
  VERSION_VAR OptiX_VERSION
)

if(OptiX_FOUND AND NOT TARGET OptiX::Headers)
  add_library(OptiX::Headers INTERFACE IMPORTED)
  set_target_properties(OptiX::Headers PROPERTIES
    INTERFACE_INCLUDE_DIRECTORIES "${OptiX_INCLUDE_DIRS}"
  )
endif()
