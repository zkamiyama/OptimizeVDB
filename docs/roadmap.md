# Roadmap and gates

| Phase | Scope | Acceptance |
|---|---|---|
| 0 | Bootstrap native core, CLI, Pixi, CI | Synthetic roundtrip; source intact; lossless/half values, metadata, types, transforms, collision and failure tests |
| 1 | PySide6 optimizer GUI, sequence jobs | Same service as CLI; progress/cancel; multiple files; per-grid options; no UI blocking |
| 2 | Performance and fidelity | EmberGen representative caches; bytes, time, peak RAM, max/mean error; compare compression, pruning and half policies; Blender/UE import tests |
| 3 | Headless OpenUSD / hdCycles proof of concept | CPU renders actual VDB; matching scene and device discovery; explicit backend status |
| 4 | Progressive A/B UI | Synchronized view, wipe and linear difference; independent progressive buffers; final equal sample budget; cancel obsolete tasks |
| 5 | GPU matrices and distribution | CPU/CUDA/OptiX/HIP/oneAPI/Metal tested on supported real hardware; native installers, clean-machine smoke tests, SBOM/licenses/signing |

Open decisions: public distribution license and Cycles/Qt redistribution obligations (do not add a project license or distribute binaries before owner decision); real target DCC versions and representative nonconfidential cache corpus; signing/notarization only when packaging is ready. Default fidelity stays conservative unless measurements support changing it.

CI is not an autonomous coding agent. PR review, CI failure diagnosis and fixes need an agent/developer session. No automatic release or paid GPU runner provisioning by default.

## Implementation status after Phase 5 initial slice

All six phases have code or workflow coverage on the development branch. This is not a claim that all acceptance gates passed.

- Phase 0–2: native and desktop synthetic CI; per-grid selection and frame concurrency implemented; real DCC corpus remains acceptance work.
- Phase 3: Hydra host and upstream hdCycles plugin; CPU smoke matrix, build and render verification required.
- Phase 4: independent progressive A/B framebuffers, synchronized orbit/zoom, split/wipe/linear difference; one persistent session per side per generation. Runtime performance measurements remain open.
- Phase 5: package staging, OS-native installers, relocated payload smoke and manual real-GPU workflow. No installer release, signing, notarization, actual GPU validation or legal clearance yet.

## Source SDK migration gate

Windows first: validate pinned source SDK, real relocated USD stage, unchanged optimizer semantics, CPU rendering and persistent Hydra revisions, actual NSIS installation. Then route Windows distribution to the new SDK with an updated license/lock approval; extend the same contract to Linux and macOS and test GPU-specific SDKs independently. The existing required matrices remain active during migration. No stable or RC release is implied by the new proof code.

## Optimized build pipeline gate

Qualify the portable Python / Inno Setup Windows installer, Clang/mold Linux and Clang-cl/LLD Windows builds, and exact-key native artifact reuse. Use approved native bundles for packaging-only builds; preserve numerical and live-render tests. Establish Linux-to-Windows MSVC-ABI cross compilation with a legally obtained sysroot and verified target SDK, then exercise the same target-side execution gates. Do not equate successful cross linking with runtime acceptance.

## Windows cross migration acceptance

All Windows C++ compilation moves to Linux. Require exact PE artifact identity and a passing target-side USD Stage, roundtrip, Python, benchmark, real/live Hydra render and Unicode-path Inno install/uninstall before considering Windows supported on the new path. Verify exact-key cache hit and artifact-only packaging; qualify GPU cross SDKs separately. Current cross-port compilation and target proof are unverified; retain all acceptance thresholds and block RC until review is updated.
