# OptimizeVDB

Cross-platform OpenVDB sequence optimizer for VFX, including EmberGen → Blender / Unreal Engine workflows.

**Development status: initial native/CLI implementation; not a production release.** GUI, Cycles and installers are planned, not yet implemented.

Originals are never modified by the application. Output defaults to an Optimized subdirectory alongside the source. Existing outputs are rejected.

## Develop

Install Pixi from https://pixi.sh/. On Windows run in an x64 MSVC Developer shell (Visual Studio Build Tools with C++/Windows SDK). On macOS install Xcode command-line tools.

```sh
pixi run -e native build
pixi run -e native test
pixi run -e native cli inspect smoke.0001.vdb
pixi run -e native cli optimize ./cache
pixi run -e native cli optimize ./cache --precision half --compression auto
```

Directory inputs scan immediate .vdb files (no recursion). File arguments can be combined. Use --output-dir for an alternate folder. Output is one JSON record per completed frame. The default preserve mode does not request extra quantization; half is explicit and applies to 32-bit scalar/vector float grids. Existing grid types/metadata are retained. The initial implementation does not perform resampling or pruning, or guarantee a size reduction. POSIX safe publication currently requires hardlink support on the destination filesystem.

## Project

- [Architecture](docs/architecture.md)
- [Roadmap](docs/roadmap.md)
- [CI](https://github.com/zkamiyama/OptimizeVDB/actions)
