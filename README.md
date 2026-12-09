# OptimizeVDB

Cross-platform OpenVDB sequence optimizer for VFX, including EmberGen → Blender / Unreal Engine workflows.

**Development status: native/CLI and desktop optimizer implementation; not a production release.** Hydra/hdCycles preview and native installers are experimental.

Originals are never modified by the application. Output defaults to an Optimized subdirectory alongside the source. Existing outputs are rejected.

## CPU requirements

The default x86-64 build target is **x86-64-v3** (AVX2, FMA, F16C, BMI1/2, SSE4.2 and the other v3 features, with OS AVX state support). Typical supported CPUs include Intel Haswell-era Core or newer and AMD Zen or newer; check the actual CPU feature set, especially low-end and virtual CPUs. Older x64 CPUs are no longer supported by these builds. Native ARM64 retains its own architecture baseline. Prebuilt third-party Pixi libraries retain their upstream compiler settings. Windows cross SDK target binaries are built from source with the v3 baseline. The legacy local MSVC developer path uses /arch:AVX2.

## Develop

Install Pixi from https://pixi.sh/. On Windows run in an x64 MSVC Developer shell (Visual Studio Build Tools with C++/Windows SDK). On macOS install Xcode command-line tools.

```sh
pixi run -e native build
pixi run -e native test
pixi run -e desktop gui
pixi run -e native benchmark
pixi run -e native cli inspect smoke.0001.vdb
pixi run -e native cli optimize ./cache
pixi run -e native cli optimize ./cache --precision half --compression auto
```

Directory inputs scan immediate .vdb files (no recursion). File arguments can be combined. Use --output-dir for an alternate folder. Output is one JSON record per completed frame. The default preserve mode does not request extra quantization; half is explicit and applies to 32-bit scalar/vector float grids. Existing grid types/metadata are retained. The initial implementation does not perform resampling or pruning, or guarantee a size reduction. POSIX safe publication currently requires hardlink support on the destination filesystem.

## Project

- [Architecture](docs/architecture.md)
- [Roadmap](docs/roadmap.md)
- [CI](https://github.com/zkamiyama/OptimizeVDB/actions)

The benchmark generates a synthetic smoke cache by default, compares active/inactive/background errors, and records timings and bytes. Pass real VDB inputs to `pixi run -e native benchmark`. Real EmberGen and DCC acceptance are outstanding.

## Compare preview (experimental)

```sh
pixi run --manifest-path renderer/pixi.toml build
pixi run -e desktop gui
```

The Compare / Render tab supports source and optimized frame selection, orbit/zoom, backend discovery, independent progressive A/B framebuffers, split, wipe and linear RGB difference. The default is concurrent A/B rendering. Turn off concurrency if memory is limited. The default concurrent A/B preview retains two independent hdCycles sessions across camera, material and volume edits using USD Scene Index updates. Stop releases resources; serial low-memory mode uses one-shot renders. Standard NanoVDB precision is retained; the FP32 framebuffer and the independent numeric VDB compare command are distinct. See [renderer](docs/renderer.md). Real GPU support is not verified merely by device detection.

## Development installers

```sh
pixi run --manifest-path renderer/pixi.toml build
pixi run -e package package
```

The OS-native installer is built from a shared onedir Python/Qt payload with private native worker runtime dependencies. See [distribution and GPU validation](docs/distribution.md) and [RC release automation](docs/rc-release.md). No binaries are published before license review; ordinary CI only uploads reports. GPU tests require actual isolated hardware.

To select particular grids for half storage, use `--precision half --half-grid density --half-grid temperature` or the GUI grid inspector. Missing or unsupported selected grids fail rather than silently being ignored. Use `--jobs 2` (or the GUI Frame workers control) for bounded frame parallelism; the default is one to limit RAM use.

### Windows source SDK proof

For the new source-built C++ dependency SDK and its independent USD Stage / render / installer verification, see [Native SDK migration](docs/native-sdk.md). The existing platform matrices remain the release gates until migration validation is complete.

### Optimized packaging

The normal Windows development installer uses Inno Setup and an isolated portable CPython runtime. It does not redistribute Microsoft VC++ runtime binaries: a compatible installed x64 runtime is reused, otherwise Setup obtains the signed official Microsoft installer (internet access and administrator permission may be required for that prerequisite). See [Build and packaging pipeline](docs/build-pipeline.md) for exact native artifact qualification, cache approval, and packaging-only builds.

Windows x64 is cross-built on Linux and qualified/packaged on Windows. See [Windows cross-build](docs/windows-cross-build.md) for owner approvals, cache and target evidence. The new cross pipeline must pass before release.
