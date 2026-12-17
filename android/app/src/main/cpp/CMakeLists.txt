cmake_minimum_required(VERSION 3.25)
project(rev2_android LANGUAGES C CXX)

# Fail loudly if the NDK toolchain is not really in effect. In the
# sibling Doritos port a cache-restored template file once compiled
# against a stale sysroot and died with a bare "'jni.h' file not
# found"; a clear message here distinguishes a poisoned
# .cxx/CMakeCache from a code error.
if(NOT ANDROID)
    message(FATAL_ERROR
        "rev2_android must be configured with the Android NDK toolchain "
        "(ANDROID is not set). Stale .cxx/CMakeCache restored from CI "
        "cache? Bump REV2_CACHE_EPOCH in android/app/build.gradle.kts.")
endif()
if(CMAKE_SYSROOT AND NOT EXISTS "${CMAKE_SYSROOT}/usr/include/jni.h")
    message(FATAL_ERROR
        "jni.h not found under CMAKE_SYSROOT=${CMAKE_SYSROOT}. The NDK "
        "sysroot does not match this runner (stale .cxx/CMakeCache "
        "restored from CI cache?). Bump REV2_CACHE_EPOCH in "
        "android/app/build.gradle.kts to force a clean reconfigure.")
endif()

set(CMAKE_CXX_STANDARD 23)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

# Target the actual device class (Galaxy S24 FE, Exynos 2400e:
# Cortex-X4/A720/A520, all armv8.2+dotprod+fp16 and beyond) instead of
# the NDK's generic armv8-a baseline. Dotprod/fp16 help the VMX-heavy
# generated guest code and renderer math; no LTO (link time/memory
# risk over ~149k generated functions for a small gain).
add_compile_options(-march=armv8.2-a+dotprod+fp16)

# Gradle passes the repository root.
set(REX_PROJECT_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/../../../../.." CACHE PATH
    "Repository root")
get_filename_component(REX_PROJECT_ROOT "${REX_PROJECT_ROOT}" ABSOLUTE)

set(REXSDK_DIR "${REX_PROJECT_ROOT}/rexglue-sdk" CACHE PATH
    "ReXGlue 0.10.0 source tree with the Android patch")
set(REV2_GENERATED_DIR "${REX_PROJECT_ROOT}/generated" CACHE PATH
    "Output of rexglue codegen")

if(NOT EXISTS "${REXSDK_DIR}/CMakeLists.txt")
    message(FATAL_ERROR
        "ReXGlue SDK not found at ${REXSDK_DIR}. Run the android workflow first.")
endif()

# SDK options for Android. SDL3 is built statically into libmain.so.
set(REXGLUE_USE_VULKAN ON CACHE BOOL "" FORCE)
set(REXGLUE_ENABLE_TRACY OFF CACHE BOOL "" FORCE)
set(REXGLUE_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(REXGLUE_ENABLE_PERF_COUNTERS OFF CACHE BOOL "" FORCE)
set(SDL_SHARED OFF CACHE BOOL "" FORCE)
set(SDL_STATIC ON CACHE BOOL "" FORCE)
set(SDL_TEST OFF CACHE BOOL "" FORCE)
set(SDL_TESTS OFF CACHE BOOL "" FORCE)
set(SDL_INSTALL OFF CACHE BOOL "" FORCE)
set(SDL_VIDEO ON CACHE BOOL "" FORCE)
set(SDL_AUDIO ON CACHE BOOL "" FORCE)
set(SDL_JOYSTICK ON CACHE BOOL "" FORCE)
set(SDL_SENSOR ON CACHE BOOL "" FORCE)
set(SDL_POWER ON CACHE BOOL "" FORCE)

# Bring-up patches (null-fault recovery, unregistered-function logging,
# spam limits; internal NACHO_* markers shared with the sibling Doritos
# port). Applied here, at configure time, so the workflow file itself
# does not need to change; the script is idempotent and fails loudly if
# the pinned SDK anchors move.
find_program(REV2_PYTHON3 NAMES python3 REQUIRED)
execute_process(
    COMMAND "${REV2_PYTHON3}" "${REX_PROJECT_ROOT}/tools/patch_rexglue.py"
            "${REXSDK_DIR}" --from-cmake
    WORKING_DIRECTORY "${REX_PROJECT_ROOT}"
    RESULT_VARIABLE REV2_PATCH_RESULT
    OUTPUT_VARIABLE REV2_PATCH_OUTPUT
    ERROR_VARIABLE REV2_PATCH_ERROR)
message(STATUS "${REV2_PATCH_OUTPUT}")
if(NOT REV2_PATCH_RESULT EQUAL 0)
    message(FATAL_ERROR
        "tools/patch_rexglue.py failed (${REV2_PATCH_RESULT}): ${REV2_PATCH_ERROR}")
endif()

add_subdirectory("${REXSDK_DIR}" rexglue EXCLUDE_FROM_ALL)

# Use the SDK include directories, including the ones it generates in its
# build tree, without pulling in the SDK objects a second time.
set(REX_SDK_INCLUDES
    "$<TARGET_PROPERTY:rexcore,INTERFACE_INCLUDE_DIRECTORIES>")

# ReXApp lives in the SDK as a source file, so the app compiles it itself.
add_library(main SHARED
    main.cpp
    "${REXSDK_DIR}/src/ui/rex_app.cpp"
)

if(EXISTS "${REV2_GENERATED_DIR}/default/sources.cmake")
    include("${REV2_GENERATED_DIR}/default/sources.cmake")
    add_library(rev2_default OBJECT ${GENERATED_SOURCES})
    target_include_directories(rev2_default PRIVATE
        "${REV2_GENERATED_DIR}/default"
        ${REX_SDK_INCLUDES})
    target_link_libraries(rev2_default PRIVATE
        fmt::fmt simde tomlplusplus spdlog::spdlog)
    target_compile_options(rev2_default PRIVATE
        -ffp-model=strict -fno-strict-aliasing -fwrapv)
    # Release already implies -O3 with the NDK toolchain; state it
    # explicitly so a build-type change cannot silently drop guest-code
    # optimization. No LTO: thin LTO over ~149k generated functions is a
    # CI link-time/memory risk for a small gain, and the SDK/runtime
    # objects it would need to see are built as separate targets anyway.
    if(CMAKE_BUILD_TYPE STREQUAL "Release")
        target_compile_options(rev2_default PRIVATE -O3)
    endif()
    # rev2_register.cpp split into chunk helpers by patch script
    # (152k SetFunction calls in one function is pathological for clang).
    if(EXISTS "${REV2_GENERATED_DIR}/default/rev2_pch.h")
        target_precompile_headers(rev2_default PRIVATE
            "${REV2_GENERATED_DIR}/default/rev2_pch.h")
    endif()
    target_link_libraries(main PRIVATE rev2_default)
else()
    message(WARNING
        "No generated guest code at ${REV2_GENERATED_DIR}/default. "
        "The APK will only present a cleared swapchain.")
endif()

target_include_directories(main PRIVATE
    "${REV2_GENERATED_DIR}/default"
    ${REX_SDK_INCLUDES})
target_compile_definitions(main PRIVATE
    REV2_ANDROID=1
    REXGLUE_BUILD_CONFIG="${CMAKE_BUILD_TYPE}")
target_link_libraries(main PRIVATE rex::ui rex::runtime SDL3::SDL3)

# The Xenos plugin is dlopened by name from the native library directory.
if(TARGET rexgpu-xenos)
    add_dependencies(main rexgpu-xenos)
endif()

if(CMAKE_BUILD_TYPE STREQUAL "Release")
    target_compile_options(main PRIVATE -O3)
endif()

# -Bsymbolic-functions (Zandatsu-measured ~0.8-1 ms/frame): the
# generated guest code makes millions of intra-library sub_* calls
# per second; binding them locally removes the PLT hop for every
# one. Deliberately NOT -fvisibility=hidden: kernel import hooks
# resolve by name across libraries and must stay exported.
target_link_options(main PRIVATE -Wl,--export-dynamic
                    -Wl,-Bsymbolic-functions)

# Stub libhardware.so (alfa4): satisfies the RADV Xclipse driver's
# DT_NEEDED on libhardware.so, which Android hides from apps. Only
# hw_get_module is imported by the driver and Mesa falls back
# gracefully when no gralloc hwmodule exists. main.cpp preloads it
# RTLD_GLOBAL so the driver dlopen resolves to this stub by SONAME.
add_library(hardware_stub SHARED hardware_stub.cpp)
set_target_properties(hardware_stub PROPERTIES OUTPUT_NAME "hardware")
target_link_options(hardware_stub PRIVATE -Wl,-soname,libhardware.so)

set_target_properties(main PROPERTIES
    OUTPUT_NAME "main"
    CXX_VISIBILITY_PRESET default
    VISIBILITY_INLINES_HIDDEN OFF)
