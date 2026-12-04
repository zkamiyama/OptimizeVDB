# Headless Hydra renderer

## Design

The application renderer host links public OpenUSD and OpenVDB APIs, not Cycles' internal C++ classes. The pinned upstream hdCycles delegate owns shader graph translation, volume loading, scene synchronization, device selection, and rendering. OpenUSD 26.05 and the pinned Cycles commit are built within a separate Pixi dependency environment. No Blender installation is required.

- Build: `pixi run --manifest-path renderer/pixi.toml build`
- CPU proof: `pixi run -e desktop python -m scripts.render_smoke`
- GUI: `pixi run -e desktop gui`
- CLI: `python -m optimizevdb devices`; `python -m optimizevdb render-compare A.vdb B.vdb --device CPU`

The C++ host authors an in-memory USD stage with named UsdVolOpenVDBAsset fields, one material with the native hdCycles principled-volume terminal and a dome light. UsdImagingGLEngine runs with Hgi/presentation disabled so there is no GL window or context requirement; the Cycles compute device is independent. A/B get the same camera, material, light, seed, sample limit, and user-selected backend. Each worker owns a persistent Hydra engine for a complete progressive render generation, then exits. Changes to camera or volume cancel the obsolete generation and start a new one; retaining the same engine across camera gestures is a future optimization.

The GUI compositor consumes separate scene-linear RGBA FP32 buffers. Intermediate difference includes Monte Carlo noise, and percent is a progress estimate, not matched spp. Both sides must converge before reporting the final comparison. The output-driver mailbox is atomic and bounded to one pending snapshot per side. Wipe, exposure and difference gain do not retrace. Voxel storage precision is upstream NanoVDB default (scalar Fp16), distinct from disk IEEE half serialization and FP32 AOVs. The existing independent OpenVDB `compare` command remains intact.

## Upstream compatibility changes

`renderer/hydra_patches.py` applies guarded substitutions against the pinned source; a changed source fails instead of silently proceeding. Changes: retain NanoVDB when building against an external USD prefix; use the same Python ABI; expose detected/compiled backend names, actual selected backend and error stats via generic Hydra settings; configure headless compute and thread count; serialize mapping of the CPU AOV so writer and snapshot reader cannot race; support Unicode Windows VDB paths through native streams. No modification to upstream volume quantization, shader algorithm or integrator. Manual backend fallback is rejected by the host. No GPU individual selection.

## Acceptance

Hosted CPU matrix must build, discover hdCycles, render real nonuniform VDB radiance, compare lossless A/B, render zero-density control, and package a relocated application with USD plugin resources. All assertions remain mandatory. Real GPU backend support requires actual hardware. Neither build nor release is claimed successful until CI passes on the exact candidate. No binary publication before license review.

References:
- https://github.com/blender/cycles/blob/6ea3d9bcd81a24e880f3b0cb71863cc8077c3288/src/hydra/render_pass.cpp
- https://github.com/blender/cycles/blob/6ea3d9bcd81a24e880f3b0cb71863cc8077c3288/src/hydra/render_delegate.cpp
- https://github.com/blender/cycles/blob/6ea3d9bcd81a24e880f3b0cb71863cc8077c3288/src/cmake/Modules/FindUSDPixar.cmake
- https://openusd.org/release/api/class_usd_imaging_g_l_engine.html

Historical direct-adapter crash: run 47283468372, GDB in Background::device_update -> ShaderManager::get_shader_id. Upstream hydra/session.cpp explicitly warns that shader.h must precede background.h or the bool overload may be selected. This is the motivation for replacing internal calls with the upstream delegate. Historical diagnostic changes remain in git history.

The historical Actions workflow name `Standalone Cycles CPU proof` is preserved for existing CI monitors; the implementation is now Hydra-based.
