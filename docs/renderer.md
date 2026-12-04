# Standalone Cycles integration (experimental)

The pinned upstream Cycles repository is compiled separately using the renderer Pixi manifest. No Blender executable is used. The small C++ adapter reads a named FloatGrid from OpenVDB, attaches a 32-bit NanoVDB volume attribute to a Cycles Volume, constructs a shared camera / environment / Principled Volume graph, and writes a top-down scene-linear RGBA buffer. The default loader's additional FP16 conversion is explicitly disabled.

Build: `pixi run --manifest-path renderer/pixi.toml build`. The CPU worker lives at `build/renderer-CPU/optimizevdb-render-worker[.exe]`. On Windows run in an x64 MSVC Developer shell. Backend builds accept `--backends CPU CUDA OPTIX HIP ONEAPI METAL` (only list the supported target subset); SDK availability and compiler compatibility are not assumed. Set OPTIMIZEVDB_RENDERER to select a specific worker. Each build has a separate install folder. GPU SDK environments must not contaminate ordinary optimizer CI.

The render protocol has devices, bounds, and render commands. The renderer reports compiled backends, detected device IDs and driver requirements separately. A render success is the actual usability gate. Manual selections never fall back. Auto ranks detected devices; failures are surfaced.

The first progressive implementation uses disjoint sample subsets and weighted accumulation, with two child processes in parallel or serial mode when memory is limited. It preserves matched samples and seed but pays startup/volume upload costs per chunk. Persistent Cycles Sessions with sample-count-tagged snapshots are the next performance gate. UI motion changes invalidate the old result; cancellation kills worker processes. There is no out-of-core promise.

Density is a selected FloatGrid; optional blackbody uses a selected temperature FloatGrid. Arbitrary vector color, heterogeneous transforms and custom shaders remain future work. Linear difference is independent of sRGB display. Real EmberGen caches, DCC appearance match, GPU backend support and build success must be tested before claiming production readiness.

Upstream primary source: https://github.com/blender/cycles/tree/6ea3d9bcd81a24e880f3b0cb71863cc8077c3288/src

### Apple Silicon build

Cycles' SSE2NEON finder expects a directory directly containing sse2neon.h, whereas conda-forge installs the header at include/sse2neon/sse2neon.h. The build driver now sets the native macOS architecture and passes SSE2NEON_INCLUDE_DIR explicitly; it fails early if the header is missing rather than falling through to unsupported x86 SSE compiler flags. Regression tests cover this layout. Reference: https://github.com/conda-forge/sse2neon-feedstock/blob/main/recipe/build.sh and the pinned Cycles src/cmake/Modules/Findsse2neon.cmake.

### Cycles adapter and Windows oneTBB linkage

The pinned Cycles `ccl::array` uses fixed-size allocation or `push_back_slow`, not std::vector::push_back. The two single-shader arrays now allocate one element directly. In Windows CI, Cycles found conda-forge's tbb.lib but MSVC's oneTBB header also injected a pragma for tbb12.lib, which was missing. The build driver adds __TBB_NO_IMPLICIT_LINKAGE=1 before the upstream source subdirectory so every translation unit uses the explicit TBB library discovered by CMake. No fake library aliases or suppression of unresolved symbols. The pinned upstream root is restored before applying the guarded patch. Regression tests cover the build patch and fail if the upstream layout changes.

Evidence: workflow run 47270714944 (all three platforms reached the adapter compilation; Windows also reported LNK1104 for tbb12.lib). Upstream headers: https://github.com/blender/cycles/blob/6ea3d9bcd81a24e880f3b0cb71863cc8077c3288/src/util/array.h and https://github.com/uxlfoundation/oneTBB/blob/master/include/oneapi/tbb/detail/_config.h.

### Open runtime failure (2377500)

The Windows, Linux and macOS renderer builds progressed beyond the previous shader array and TBB errors. Linux/macOS then failed in actual render subprocesses, and the Python error showed only an OCIO informational message, not the exit status or stdout. The message does not prove OCIO caused the failure. This revision adds stage checkpoints, both output streams, native exit status, optional Linux GDB replay for a crashed synthetic render, and the upstream standalone system initialization call. Root cause and runtime acceptance are still open; no tests were disabled.

### Confirmed native crash (aa681414)

The three OS builds pass, but the renderer crashes after session.start, while waiting for the rendering thread. Linux and macOS report SIGSEGV; Windows reports 0xC0000005. Session creation, VDB attachment, shader construction, camera settings and session reset return successfully. This rules out the earlier compilation failures and establishes a native invalid memory access; the OCIO info message alone does not diagnose it. Linux CI previously reported "GDB unavailable". Install GDB explicitly on the hosted Linux runner, enable lightweight C++ debug symbols, and emit Cycles Progress status transitions. A failing render is replayed under GDB without changing the original test assertions. The runtime root cause remains unconfirmed until the native stack is obtained. No acceptance gate is waived.

### Background shader crash repair (b6a49420)

Linux GDB reported SIGSEGV in ShaderManager::get_shader_id (shader.cpp:511) called by Background::device_update (background.cpp:68), after shader compilation. Windows and macOS stopped at the same Updating Background progress stage. The stack identifies the invalid shader access but does not by itself establish why its pointer became invalid.

Change the adapter to use the scene-owned implicit default world shader, as in upstream cycles_xml.cpp's xml_read_background. Remove the redundant explicit Background::shader assignment and BackgroundLight geometry for the uniform environment: upstream LightManager::test_enabled_lights disables its MIS for a spatially constant world. Verify the effective world shader belongs to this scene, has a graph and a live reference before starting the render. Keep the actual VDB, shader, sample-subset and lossless comparison gates. Add a real zero-density render control to prove that the world is uniform and the VDB causes a measurable radiance change. Do not claim the crash is resolved until the new CPU matrix passes.

Evidence: https://github.com/zkamiyama/OptimizeVDB/actions/runs/47283468372/job/144874397747
Upstream: https://github.com/blender/cycles/blob/6ea3d9bcd81a24e880f3b0cb71863cc8077c3288/src/app/cycles_xml.cpp and https://github.com/blender/cycles/blob/6ea3d9bcd81a24e880f3b0cb71863cc8077c3288/src/scene/light.cpp.
