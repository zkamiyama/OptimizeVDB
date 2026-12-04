# Roadmap and gates

| Phase | Scope | Acceptance |
|---|---|---|
| 0 | Bootstrap native core, CLI, Pixi, CI | Synthetic roundtrip; source intact; lossless/half values, metadata, types, transforms, collision and failure tests |
| 1 | PySide6 optimizer GUI, sequence jobs | Same service as CLI; progress/cancel; multiple files; per-grid options; no UI blocking |
| 2 | Performance and fidelity | EmberGen representative caches; bytes, time, peak RAM, max/mean error; compare compression, pruning and half policies; Blender/UE import tests |
| 3 | Standalone Cycles proof of concept | CPU renders actual VDB; matching scene and device discovery; explicit backend status |
| 4 | Progressive A/B UI | Synchronized view, wipe and linear difference; matched samples; cancel obsolete tasks |
| 5 | GPU matrices and distribution | CPU/CUDA/OptiX/HIP/oneAPI/Metal tested on supported real hardware; native installers, clean-machine smoke tests, SBOM/licenses/signing |

Open decisions: public distribution license and Cycles/Qt redistribution obligations (do not add a project license or distribute binaries before owner decision); real target DCC versions and representative nonconfidential cache corpus; signing/notarization only when packaging is ready. Default fidelity stays conservative unless measurements support changing it.

CI is not an autonomous coding agent. PR review, CI failure diagnosis and fixes need an agent/developer session. No automatic release or paid GPU runner provisioning by default.
