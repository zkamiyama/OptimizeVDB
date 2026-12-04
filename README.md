# OptimizeVDB

Cross-platform OpenVDB sequence optimizer for VFX, including EmberGen → Blender / Unreal Engine workflows.

**Development status: early implementation, not a production release.**

The product uses a native C++ OpenVDB core, a Python CLI and PySide6 Qt Widgets desktop UI. Pixi manages development dependencies; GitHub Actions builds and tests the code. A standalone Cycles renderer is planned for progressive A/B comparisons. ZibraVDB is not a dependency.

The original files are never modified. Optimized files are written into an `Optimized` subdirectory by default.

See [architecture](docs/architecture.md) and [development roadmap](docs/roadmap.md) as they are added. 
