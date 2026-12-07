# Test the same legacy flag policy used by older dependency ports.
cmake_minimum_required(VERSION 3.10...3.14)
project(OptimizeVDBCrossCRT LANGUAGES C CXX)

if(NOT CMAKE_CROSSCOMPILING OR NOT CMAKE_SYSTEM_NAME STREQUAL "Windows")
  message(FATAL_ERROR "This is a Linux-to-Windows toolchain probe")
endif()
if(NOT CMAKE_TRY_COMPILE_CONFIGURATION STREQUAL "Release")
  message(FATAL_ERROR "Windows cross compiler probes must use the Release CRT")
endif()

# Link actual executables against the supplied Windows SDK/CRT; do not run
# them on Linux or replace executable link checks with static-library checks.
try_compile(c_ok SOURCE_FROM_CONTENT crt_probe.c [=[
#if !defined(_DLL) || defined(_DEBUG)
#error Expected release dynamic MSVC CRT (/MD)
#endif
#if !defined(__AVX__) || !defined(__AVX2__) || !defined(__FMA__) || !defined(__F16C__) || !defined(__BMI__) || !defined(__BMI2__) || !defined(__LZCNT__) || !defined(__MOVBE__) || !defined(__POPCNT__) || !defined(__SSSE3__) || !defined(__SSE4_1__) || !defined(__SSE4_2__) || !defined(__XSAVE__)
#error Expected x86-64-v3 target features
#endif
#include <stdio.h>
int main(int argc, char **argv) { return puts(argv[argc - 1]) < 0; }
]=] NO_CACHE OUTPUT_VARIABLE c_log)
if(NOT c_ok)
  message(FATAL_ERROR "Windows C release CRT link probe failed:\n${c_log}")
endif()

try_compile(cxx_ok SOURCE_FROM_CONTENT crt_probe.cpp [=[
#if !defined(_DLL) || defined(_DEBUG)
#error Expected release dynamic MSVC CRT (/MD)
#endif
#if !defined(__AVX__) || !defined(__AVX2__) || !defined(__FMA__) || !defined(__F16C__) || !defined(__BMI__) || !defined(__BMI2__) || !defined(__LZCNT__) || !defined(__MOVBE__) || !defined(__POPCNT__) || !defined(__SSSE3__) || !defined(__SSE4_1__) || !defined(__SSE4_2__) || !defined(__XSAVE__)
#error Expected x86-64-v3 target features
#endif
#include <string>
int main(int argc, char **argv) {
    return std::string(argv[argc - 1]).empty();
}
]=] NO_CACHE OUTPUT_VARIABLE cxx_log)
if(NOT cxx_ok)
  message(FATAL_ERROR "Windows C++ release CRT link probe failed:\n${cxx_log}")
endif()
message(STATUS "OVDB_WINDOWS_RELEASE_CRT_LINK_OK")
message(STATUS "OVDB_WINDOWS_X86_64_V3_OK")

# Modern C++20, DLL boundary, exception handling and resource compilation.
enable_language(RC)
add_library(ovdb-toolchain-dll SHARED boundary.cpp probe.rc)
target_compile_features(ovdb-toolchain-dll PRIVATE cxx_std_20)
# Exercise actual SDK header case lookup in PCH creation and consumption.
if(NOT OVDB_SDK_HEADER_OVERLAY)
  message(FATAL_ERROR "Gate 0 requires the derived Windows SDK header view")
endif()
target_precompile_headers(ovdb-toolchain-dll PRIVATE
  "$<$<COMPILE_LANGUAGE:CXX>:${CMAKE_CURRENT_SOURCE_DIR}/probe-pch.hpp>")
# Use the existing OpenUSD MSVC numeric warnings under clang-cl.
target_compile_options(ovdb-toolchain-dll PRIVATE
  "$<$<COMPILE_LANGUAGE:CXX>:/W3;/wd4003;/wd4244;/wd4305;/wd4267;/wd4506;/wd4091;/wd4273;/wd4180;/wd4334>")
add_executable(ovdb-toolchain-probe main.cpp probe.rc)
target_compile_features(ovdb-toolchain-probe PRIVATE cxx_std_20)
# Exact spellings which failed in the first OpenUSD arch DLL link.
# main.cpp additionally requests Shlwapi.lib via a COFF /DEFAULTLIB directive.
if(NOT OVDB_SDK_LIBRARY_OVERLAY)
  message(FATAL_ERROR "Gate 0 requires the derived Windows SDK library view")
endif()
target_link_libraries(ovdb-toolchain-probe PRIVATE ovdb-toolchain-dll Ws2_32.lib Dbghelp.lib)
