# Architecture

## Product constraints

Optimize OpenVDB files/sequences for EmberGen → Blender / Unreal Engine, with a native GUI and CLI on Windows, Linux, macOS. No ZibraVDB dependency. Preserve originals; default output is an Optimized directory beside each input. Avoid opaque extraction of a full application into Temp every launch.

## Layers

| Layer | Choice |
|---|---|
| Native optimization | C++ / OpenVDB direct API; vdb_tool only for diagnostic comparison |
| Application | Python shared job planning, process execution, validation, reporting |
| UI | PySide6 Qt Widgets; no Bun, WebView or WebGPU |
| Preview | OpenUSD headless Hydra host + upstream hdCycles delegate in isolated processes |
| Packaging | Windows standalone CPython + Inno Setup; macOS/Linux PyInstaller plus pkg/deb during migration |
| Environment | Pixi default/native; separate renderer manifest, optional CUDA toolchain, vendor SDKs when needed, package environment |

The C++ worker is called as a child process, not via a Python FFI. One frame per worker invocation in the initial slice keeps memory use bounded by the largest frame, not the sequence; persistent workers and bounded parallelism will be benchmarked later.

## Optimization behavior

Initial implementation: OpenVDB-native compression and optional half serialization for FloatGrid and Vec3SGrid. Other types pass through unchanged. Preserve the original per-grid storage precision by default. Half is explicitly lossy, even where it does not change the in-memory grid type. Reject nonfinite/out-of-range values rather than clipping. No resampling, grid removal, sparsification or pruning until their effects are separately tested. Output may grow; report actual bytes. Preserve metadata and transforms; writer-generated bookkeeping may change. No claim of bit-identical file bytes.

Stage into a temporary directory on the destination filesystem and publish only after the worker completes. Existing output is an error; partial completed sequences can be resumed by selecting remaining frames. No in-place optimization. UTF-8/Unicode paths use native filesystem streams; seekable OpenVDB archive writes retain grid offsets. The OpenVDB 13.0 API is the initial dependency baseline; format compatibility with DCC targets must be tested.

## Renderer (Hydra migration)

Use a public OpenUSD host with upstream hdCycles. Two persistent Hydra/Cycles sessions across USD Stage edits (default concurrent mode); no repeated sample-subset processes. Use standard NanoVDB precision, separate linear FP32 AOVs, backend-level Auto/manual selection. GUI composes split/wipe/difference; numeric VDB comparison remains an independent CLI/CI operation. Pin OpenUSD 26.05 and Cycles, enable NanoVDB in the same Pixi dependency prefix. Acceptance requires real volume rendering and relocated package tests on each OS; GPU backends require real devices.

## References for implementation

- OpenVDB source at v13.0.0: https://github.com/AcademySoftwareFoundation/openvdb/tree/v13.0.0/openvdb/openvdb
- OpenVDB build docs: https://www.openvdb.org/documentation/doxygen/build.html
- GridBase half storage: https://www.openvdb.org/documentation/doxygen/classopenvdb_1_1v13__2_1_1GridBase.html
- Conda-forge recipe: https://github.com/conda-forge/openvdb-feedstock/tree/main/recipe
- Pixi CI: https://pixi.prefix.dev/latest/integration/ci/github_actions/

### Linux installer dependency contract

The Ubuntu 24.04 DEB is produced from a relocated payload, not a Pixi environment. Scan every dynamic ELF (including Qt and USD plugins) with Debian's dpkg-shlibdeps in separate private app/native/renderer groups; record the calculated Depends in the report. Missing library metadata or ambiguous library providers is a hard error. The disposable Linux CI builder may opt in to APT/apt-file installation of missing scanner prerequisites; local builds never install them implicitly. Keep explicitly known dynamic GLVND/Qt platform dependencies as system packages. Do not bundle OS GPU drivers. The Linux installer gate installs the actual DEB via APT in ubuntu:24.04 without host library mounts, then runs CLI optimization, comparison, real CPU render, source hash verification and GUI startup as a non-root user. The headless gate does not certify Wayland/X11 desktop or GPU compatibility. Windows/macOS retain their native installer tests.

### Windows installer dependency contract

Resolve each x64 native/render worker's PE import closure in a single private DLL namespace, scanning all staged plugins as additional roots. Prefer that worker's staged files and its exact Pixi prefix over host DLLs. Names are case-insensitive; differing private files with the same name are a hard error, with paths reported. Before any Windows proof render and again before packaging, normalize the renderer's MSVC v14 CRT family to the explicit Pixi vc14_runtime package in Library/bin: validate package ownership, x64 PE versions, no downgrade from CMake-installed files, and identical prefix mirrors. Record source package, versions, hashes and replaced files in the build/package evidence. This is an explicit single-source normalization, not a generic conflict exemption. Other DLLs (including zlib and OpenMP) retain strict collision checks. VC redistributables must be private; Windows 10/11 (and supported Windows Server) provide UCRT and virtual API sets, which are not copied from the Windows SDK. Only Windows OS components may be satisfied by System32. Do not use ambient PATH to resolve private dependencies. Windows smoke tests use a system-only PATH and the installed payload. Static PE analysis covers ordinary imports; delayed/dynamic GPU dependencies still require backend-specific runtime verification.

Windows frozen-process isolation: the PyInstaller bootloader's SetDllDirectoryW setting is inherited by children, independently of PATH. Every native worker launch (optimizer, request, one-shot render and persistent renderer) clears that setting under a shared spawn-only lock and immediately restores the application's directory. Child PATH contains only its private worker locations and Windows system directories, with GUI Python/Qt overrides removed. Actual installer smoke remains mandatory. CI enables native phase logging and a diagnostic-only Windows exception handler reporting raw module-relative addresses; on packaged CLI render failure a direct native replay distinguishes staged runtime problems from the frozen parent without changing the original failure result.

### Source-built Native SDK migration

See [Native SDK migration](native-sdk.md). The Windows-first proof uses a pinned vcpkg dependency registry and upstream OpenVDB 13.0.0/OpenUSD 26.05 source builds with Python disabled. Pixi manages development/application tools rather than C++ SDK packages. Both native workers share the same ABI and a single preserved runtime install tree, separate from the frozen GUI's DLL namespace. The actual USD Stage/schema probe precedes the costly Cycles build, then real render and relocated/installed smoke gates remain mandatory. SDK reuse is keyed by compiler and exact inputs; remote binary caches require explicit owner approval. Legacy CI stays in place until the Windows proof is green; no SDK RC until dependency review covers the new SDK. Monolithic USD and other OS/backend migrations are not yet validated.

Dependency selection policy: treat OpenUSD/hdCycles/OpenVDB and their C++ ABI dependencies as one qualified SDK release, not independent latest-version choices. Preserve the known-good Pixi installer baseline while the source-built SDK is qualified. Use small, traceable upstream backports against pinned sources when necessary; do not invent additional providers or relax acceptance gates. Update the SDK deliberately as a unit, separately from application changes.

### Qualified native runtime and portable application

See [Build and packaging pipeline](build-pipeline.md). The existing green Pixi native dependency baseline now has an independent qualified runtime tree (native/renderer, notices, immutable file inventory, real CPU render evidence). Exact input/target/compiler/lock-matched approved artifacts may be reused without rebuilding OpenUSD/Cycles; every consumer repeats the real render and installer smoke. Application files are not part of the native build identity. Windows uses an independent hash-pinned CPython distribution with hash-pinned wheels and small Clang-cl/LLD launchers; no PyInstaller bootloader on the normal Windows path. Native workers remain isolated. Linux uses the target Clang sysroot plus mold and local sccache, while macOS remains native. Full Windows source SDK and Linux-to-Windows C++ cross builds are still qualification gates, not established release capability.

### Windows host/target separation

[Windows cross-build and target qualification](windows-cross-build.md) replaces Windows-hosted compilation with one Linux MSVC-ABI cross producer and Windows execution-only consumer. The consumer runs the old native, benchmark, CPU and installer gates against the transferred exact binaries, including both launchers. Cache only runtime-only artifacts after target qualification. Keep Microsoft SDK development files local to Linux; do not autoaccept SDK or redistribution terms. No fallback compilation on Windows.
