"""Guarded, small compatibility changes to the pinned hdCycles delegate.

No changes to shading, integrator, VDB precision or sample accumulation.
"""
from pathlib import Path

def replace_once(source, old, new):
    if source.count(old) != 1:
        raise RuntimeError("Pinned upstream changed: " + old[:160])
    return source.replace(old, new, 1)

def enable_nanovdb(source):
    source = replace_once(source,
        '  message(STATUS "NanoVDB is not part of the USD package, disabling WITH_CYCLES_NANOVDB")\n  set(WITH_CYCLES_NANOVDB OFF)',
        '  # NanoVDB is supplied by the same Pixi prefix as OpenVDB, not by USD.')
    return replace_once(source, '  unset(_pxr_library_dir)', '''  # The external USD package and this build share one Python ABI.
  find_package(Python3 REQUIRED COMPONENTS Interpreter Development)
  set(USD_OVERRIDE_PYTHON ON)
  set(PYTHON_VERSION_NO_DOTS "${Python3_VERSION_MAJOR}${Python3_VERSION_MINOR}")
  set(PYTHON_INCLUDE_DIRS ${Python3_INCLUDE_DIRS})
  set(PYTHON_LIBRARIES Python3::Python)
  unset(_pxr_library_dir)''')

def delegate(source):
    source = replace_once(source, '  params.threads = 0;\n  params.background = false;', '''  params.threads = 0;
  if (const std::string count = TfGetenv("OPTIMIZEVDB_RENDER_THREADS"); !count.empty()) {
    params.threads = std::stoi(count);
  }
  params.headless = true;
  params.use_auto_tile = false;
  params.background = false;''')
    source = replace_once(source, '    if (info.meets_driver_requirement) {', '    if (info.meets_driver_requirement && info.has_nanovdb) {')
    source = replace_once(source, '  const Stats &stats = _renderParam->session->stats;', '''  const auto *session = _renderParam->session;
  const Stats &stats = session->stats;''')
    source = replace_once(source, '{"rendererName", VtValue("Cycles")}', '''{"rendererName", VtValue("Cycles")},
          {"optimizevdb:error", VtValue(session->progress.get_error() ?
              session->progress.get_error_message() :
              (session->device->have_error() ? session->device->error_message() : std::string()))}''')
    source = replace_once(source, '  if (key == HdCyclesRenderSettingsTokens->device) {\n    return VtValue(TfToken(Device::string_from_type(session->params.device.type)));\n  }', '''  if (key == TfToken("optimizevdb:compiled_backends")) {
    VtArray<std::string> result;
    for (const auto type : Device::available_types()) {
      result.push_back(Device::string_from_type(type));
    }
    return VtValue(result);
  }
  if (key == TfToken("optimizevdb:available_backends")) {
    VtArray<std::string> result;
    for (const auto &info : Device::available_devices()) {
      if (info.meets_driver_requirement && info.has_nanovdb) {
        const auto name = Device::string_from_type(info.type);
        if (std::find(result.begin(), result.end(), name) == result.end()) {
          result.push_back(name);
        }
      }
    }
    return VtValue(result);
  }
  if (key == HdCyclesRenderSettingsTokens->device) {
    const auto &device = session->params.device;
    return VtValue(TfToken(Device::string_from_type(
        device.multi_devices.empty() ? device.type : device.multi_devices.front().type)));
  }''')
    source = replace_once(source, '#include <pxr/base/tf/getenv.h>', '#include <pxr/base/tf/getenv.h>\n#include <pxr/base/vt/array.h>\n#include <algorithm>')
    return source

def buffer_header(source):
    return replace_once(replace_once(source, '#include <pxr/imaging/hd/renderBuffer.h>',
        '#include <pxr/imaging/hd/renderBuffer.h>\n#include <mutex>'),
        '  std::vector<uint8_t> _data;', '  std::mutex _mapMutex;\n  std::vector<uint8_t> _data;')

def buffer_source(source):
    source = replace_once(source, 'bool /*multiSampled*/)\n{', 'bool /*multiSampled*/)\n{\n  const std::lock_guard<std::mutex> lock(_mapMutex);')
    source = replace_once(source, 'void HdCyclesRenderBuffer::_Deallocate()\n{', 'void HdCyclesRenderBuffer::_Deallocate()\n{\n  const std::lock_guard<std::mutex> lock(_mapMutex);')
    source = replace_once(source, 'void *HdCyclesRenderBuffer::Map()\n{', 'void *HdCyclesRenderBuffer::Map()\n{\n  _mapMutex.lock();')
    source = replace_once(source, '  if (!_resource.IsEmpty()) {\n    return nullptr;', '  if (!_resource.IsEmpty() || _dataSize == 0) {\n    _mapMutex.unlock();\n    return nullptr;')
    source = replace_once(source, '  --_mapped;', '  --_mapped;\n  _mapMutex.unlock();')
    return source

def field_source(source):
    # OpenVDB File takes a narrow path on Windows. Keep the standard fast
    # single-grid path on all other paths; use native-path Stream only for
    # non-ASCII Windows paths. Precision and clipping remain upstream defaults.
    source = replace_once(source, '#  include "scene/image_vdb.h"', '''#  include "scene/image_vdb.h"
#  ifdef _WIN32
#    include <openvdb/io/Stream.h>
#    include <filesystem>
#    include <fstream>
#    include <algorithm>
#  endif''')
    return replace_once(source, '      openvdb::io::File file(filePath);', '''#ifdef _WIN32
      if (std::any_of(filePath.begin(), filePath.end(), [](unsigned char c) { return c >= 128; })) {
        std::ifstream input(std::filesystem::u8path(filePath), std::ios::binary);
        if (!input) {
          throw openvdb::IoError("Cannot open Unicode VDB path");
        }
        openvdb::io::Stream stream(input, false);
        const auto grids = stream.getGrids();
        for (const auto &candidate : *grids) {
          if (candidate->getName() == gridName) {
            grid = candidate;
            break;
          }
        }
        return;
      }
#endif
      openvdb::io::File file(filePath);''')

def output_source(source):
    # Map can fail before allocation; do not unmap or write through null.
    source = replace_once(source,
        '        float *const data = static_cast<float *>(renderBuffer->Map());',
        '        float *const data = static_cast<float *>(renderBuffer->Map());\n        if (!data) {\n          return false;\n        }')
    return replace_once(source,
        '          renderBuffer->Map();\n          renderBuffer->WritePixels',
        '          if (!renderBuffer->Map()) {\n            return false;\n          }\n          renderBuffer->WritePixels')

PATCHES = {
    "src/cmake/Modules/FindUSDPixar.cmake": enable_nanovdb,
    "src/hydra/render_delegate.cpp": delegate,
    "src/hydra/render_buffer.h": buffer_header,
    "src/hydra/render_buffer.cpp": buffer_source,
    "src/hydra/field.cpp": field_source,
    "src/hydra/output_driver.cpp": output_source,
}

def apply(checkout: Path):
    for name, transform in PATCHES.items():
        path = checkout / name
        path.write_text(transform(path.read_text(encoding="utf-8")), encoding="utf-8")
