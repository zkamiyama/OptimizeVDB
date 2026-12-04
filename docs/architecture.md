# Architecture

## Product constraints

Optimize OpenVDB files/sequences for EmberGen → Blender / Unreal Engine, with a native GUI and CLI on Windows, Linux, macOS. No ZibraVDB dependency. Preserve originals; default output is an Optimized directory beside each input. Avoid opaque extraction of a full application into Temp every launch.

## Layers

| Layer | Choice |
|---|---|
| Native optimization | C++ / OpenVDB direct API; vdb_tool only for diagnostic comparison |
| Application | Python shared job planning, process execution, validation, reporting |
| UI | PySide6 Qt Widgets; no Bun, WebView or WebGPU |
| Preview | Standalone Cycles candidate in a separate native renderer worker |
| Packaging | PyInstaller onedir plus platform installer: Windows NSIS, macOS pkg, Linux deb (experimental) |
| Environment | Pixi default/native; separate renderer manifest, optional CUDA toolchain, vendor SDKs when needed, package environment |

The C++ worker is called as a child process, not via a Python FFI. One frame per worker invocation in the initial slice keeps memory use bounded by the largest frame, not the sequence; persistent workers and bounded parallelism will be benchmarked later.

## Optimization behavior

Initial implementation: OpenVDB-native compression and optional half serialization for FloatGrid and Vec3SGrid. Other types pass through unchanged. Preserve the original per-grid storage precision by default. Half is explicitly lossy, even where it does not change the in-memory grid type. Reject nonfinite/out-of-range values rather than clipping. No resampling, grid removal, sparsification or pruning until their effects are separately tested. Output may grow; report actual bytes. Preserve metadata and transforms; writer-generated bookkeeping may change. No claim of bit-identical file bytes.

Stage into a temporary directory on the destination filesystem and publish only after the worker completes. Existing output is an error; partial completed sequences can be resumed by selecting remaining frames. No in-place optimization. UTF-8/Unicode paths use native filesystem streams; seekable OpenVDB archive writes retain grid offsets. The OpenVDB 13.0 API is the initial dependency baseline; format compatibility with DCC targets must be tested.

## Renderer (experimental implementation)

Build standalone Cycles, not Blender runtime. Enumerate compiled, detected and usable device capabilities separately. Auto mode and manual device/backend setting: CPU, CUDA, OptiX, HIP, oneAPI, Metal as supported by platform and actual build. Never silently fall back from a manual selection.

Compare source/optimized frame A/B with synchronized camera, transforms, light, shader, exposure and seed. The initial implementation uses disjoint Cycles sample subsets with concurrent A/B renders and weighted accumulation; paired checkpoints have equal sample counts. Persistent sessions are still a performance target. The Compare tab implements split, wipe and linear FP32 RGB difference; changing display sliders does not retrace. Interactive navigation cancels obsolete generations. Do not require a GPU to optimize files. Investigate RAM/VRAM budget, out-of-core limitations and real-device testing before claiming support.

## References for implementation

- OpenVDB source at v13.0.0: https://github.com/AcademySoftwareFoundation/openvdb/tree/v13.0.0/openvdb/openvdb
- OpenVDB build docs: https://www.openvdb.org/documentation/doxygen/build.html
- GridBase half storage: https://www.openvdb.org/documentation/doxygen/classopenvdb_1_1v13__2_1_1GridBase.html
- Conda-forge recipe: https://github.com/conda-forge/openvdb-feedstock/tree/main/recipe
- Pixi CI: https://pixi.prefix.dev/latest/integration/ci/github_actions/
