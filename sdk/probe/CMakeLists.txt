cmake_minimum_required(VERSION 3.24)
project(OptimizeVDBSDKProbe LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
find_package(pxr CONFIG REQUIRED)
add_executable(usd-stage-probe stage.cpp)
target_link_libraries(usd-stage-probe PRIVATE usd sdf usdGeom usdVol usdShade usdLux tf arch)

# Dynamically loaded, never linked into the stage probe. Exercise a subscriber
# that is already active before this DLL is loaded, as with hdCycles.
add_library(ovdb-usd-registry-probe MODULE registry-plugin.cpp registry-plugin-second.cpp)
target_compile_definitions(ovdb-usd-registry-probe PRIVATE
    MFB_PACKAGE_NAME=ovdbUsdRegistryProbe MFB_ALT_PACKAGE_NAME=ovdbUsdRegistryProbe)
target_link_libraries(ovdb-usd-registry-probe PRIVATE tf arch)
set_target_properties(ovdb-usd-registry-probe PROPERTIES PREFIX "")
add_dependencies(usd-stage-probe ovdb-usd-registry-probe)
