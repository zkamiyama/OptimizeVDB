# Headless Hydra renderer

## Design

The application renderer host links public OpenUSD and OpenVDB APIs, not Cycles' internal C++ classes. The pinned upstream hdCycles delegate owns shader graph translation, volume loading, scene synchronization, device selection, and rendering. OpenUSD 26.05 and the pinned Cycles commit are built within a separate Pixi dependency environment. No Blender installation is required.

- Build: `pixi run --manifest-path renderer/pixi.toml build`
- CPU proof: `pixi run -e desktop python -m scripts.render_smoke`
- GUI: `pixi run -e desktop gui`
- CLI: `python -m optimizevdb devices`; `python -m optimizevdb render-compare A.vdb B.vdb --device CPU`

The C++ host authors an in-memory USD stage with named UsdVolOpenVDBAsset fields, one material with the native hdCycles principled-volume terminal and a dome light. UsdImagingGLEngine runs with Hgi/presentation disabled so there is no GL window or context requirement; the Cycles compute device is independent. A/B get the same camera, material, light, seed, sample limit, and user-selected backend. The default concurrent preview retains two Hydra engines, USD stages, devices and volume caches across convergence and edits. USD Stage camera, shader and volume-field edits flow through the explicitly enabled Scene Index. Renderer settings and AOV framing are changed through the public engine API. Only device changes, explicit serial low-memory mode or Stop recreate/release the workers. Serial mode intentionally trades reuse for reduced peak memory.

The GUI compositor consumes separate scene-linear RGBA FP32 buffers. Intermediate difference includes Monte Carlo noise, and percent is a progress estimate, not matched spp. Both sides must converge before reporting the final comparison. The request and output mailboxes are atomic and bounded to one slot per side. A generation identifier carried in actual render-buffer view metadata prevents old tiles being tagged with new requests; both displayed AOVs must match the current generation. Bounds are cached for unchanged VDB fields. Wipe, exposure and difference gain do not retrace. Voxel storage precision is upstream NanoVDB default (scalar Fp16), distinct from disk IEEE half serialization and FP32 AOVs. The existing independent OpenVDB `compare` command remains intact.

## Upstream compatibility changes

`renderer/hydra_patches.py` applies guarded substitutions against the pinned source; a changed source fails instead of silently proceeding. Changes: retain NanoVDB when building against an external USD prefix; use the same Python ABI; expose detected/compiled backend names, actual selected backend and error stats via generic Hydra settings; configure headless compute and thread count; serialize mapping of the CPU AOV so writer and snapshot reader cannot race; support Unicode Windows VDB paths through native streams; report field-load/reset counters and actual rendered-generation identity. No modification to upstream volume quantization, shader algorithm or integrator. Manual backend fallback is rejected by the host. No GPU individual selection.

## Acceptance

Hosted CPU matrix must build, discover hdCycles, render real nonuniform VDB radiance, compare lossless A/B, render zero-density control, verify camera/material edits retain VDB loads and a changed field rebinds, and package a relocated application with USD plugin resources. All assertions remain mandatory. Real GPU backend support requires actual hardware. Neither build nor release is claimed successful until CI passes on the exact candidate. No binary publication before license review.

References:
- https://github.com/blender/cycles/blob/6ea3d9bcd81a24e880f3b0cb71863cc8077c3288/src/hydra/render_pass.cpp
- https://github.com/blender/cycles/blob/6ea3d9bcd81a24e880f3b0cb71863cc8077c3288/src/hydra/render_delegate.cpp
- https://github.com/blender/cycles/blob/6ea3d9bcd81a24e880f3b0cb71863cc8077c3288/src/cmake/Modules/FindUSDPixar.cmake
- https://openusd.org/release/api/class_usd_imaging_g_l_engine.html

Historical direct-adapter crash: run 47283468372, GDB in Background::device_update -> ShaderManager::get_shader_id. Upstream hydra/session.cpp explicitly warns that shader.h must precede background.h or the bool overload may be selected. This is the motivation for replacing internal calls with the upstream delegate. Historical diagnostic changes remain in git history.

The historical Actions workflow name `Standalone Cycles CPU proof` is preserved for existing CI monitors; the implementation is now Hydra-based.

Compiler compatibility: the initial Hydra build on Linux and macOS failed because `openvdb/io/Stream.h` does not define `FloatGrid` or `initialize`, and USD 26.05 uses `GfCamera::FOVVertical`. The public host now includes `openvdb/openvdb.h` explicitly and uses the declared enum value. Evidence: Actions run 47288002892. The new build and live-scene smoke must still pass.

### Native volume terminal spelling (51ffc72)

All three hosted CPU builds and the normal CI passed, but the real-render gate failed with `Blank/nonvarying VDB render` on all OSes; installer verification stopped at the same gate. The pinned hdCycles material translator uses the authored terminal source output name verbatim in ShaderNode::output(), which performs case-sensitive lookup of ShaderIO::name() (the socket UI name). PrincipledVolumeNode declares `SOCKET_OUT_CLOSURE(volume, "Volume")`. Author the material terminal as `outputs:cycles:volume` connected to shader `outputs:Volume`, not lowercase `outputs:volume`. This is a concrete incorrect connection in the host, not a change to upstream rendering or precision. CI now emits the authored USD stage and bounded native logs even on exit 0, and prints the actual pixel range and zero-density control before enforcing the unchanged image-quality thresholds. No field-load, camera reuse or lossless A/B gate is skipped. The complete runtime fix remains to be verified by CI.
Evidence: https://github.com/zkamiyama/OptimizeVDB/actions/runs/47289410343
Sources: https://github.com/blender/cycles/blob/6ea3d9bcd81a24e880f3b0cb71863cc8077c3288/src/hydra/material.cpp and https://github.com/blender/cycles/blob/6ea3d9bcd81a24e880f3b0cb71863cc8077c3288/src/scene/shader_graph.h
