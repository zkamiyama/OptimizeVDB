# Agent instructions

- Read docs/architecture.md and docs/roadmap.md before architectural changes.
- Preserve source VDBs; never write into an input file. Default output is Optimized/ beside the source files. Never silently overwrite existing output.
- The CLI and GUI must call the same Python application service and C++ OpenVDB core. Do not substitute vdb_tool for the product core.
- Preserve grid names, transforms, classes, vector semantics, file/grid metadata and unsupported grid types; fail visibly rather than silently dropping data. File size may grow; report actual bytes.
- Lossy behavior must be explicit. Validate half precision eligibility and range; do not assume volume density is the only grid.
- Use Pixi for supported dependencies and commit pixi.lock once resolved. Separate GPU SDK environments; never download CUDA/HIP/oneAPI/Metal toolchains for ordinary CPU tests.
- GitHub Actions: test Linux, Windows, macOS; use focused PRs after bootstrap. Do not claim a build is successful without a green run. Do not merge failing PRs. GPU hardware and host-application compatibility are separate acceptance gates.
- Record material decisions and unresolved work in issues/docs. Escalate only irreversible/product-policy decisions (license, signing credentials, distribution scope, material quality defaults). Do not store credentials or actual production caches in the repo.

- Development may continue while CI is running or failing; fix failures in follow-up commits. Do not mark a gate passed until its exact implementation has been verified.
- The public repo must not upload installers or proprietary SDKs before licensing/redistribution is cleared. GPU real-device tests are manual, isolated, dedicated self-hosted workflows. Do not run public PR code on self-hosted GPU machines.

- A failing required test is a release blocker, not a waiver. Continue coding in parallel if requested, but track every current failure, identify the root cause, preserve meaningful assertions, and require green runs on the exact candidate revision. Never use continue-on-error, skip, weaker tolerances, or dummy render output to mask a failure. Diagnostic-only changes must be described as such until the actual fault is fixed.

- Renderer integration uses public OpenUSD APIs and the upstream hdCycles plugin. Do not create Cycles Scene/Shader/Session nodes in the application host. Preserve upstream VDB precision and limit patches to build compatibility, backend capability reporting, headless buffer safety and Unicode file paths. A/B buffers are independently progressive; numerical VDB comparison remains separate.

- Interactive Hydra previews must retain the USD Stage, renderer and VDB data across camera/material updates. Author scene changes through USD/Scene Index; render settings via public Hydra controls. Camera-only updates must not re-query VDB bounds or reload fields. Tag AOVs by actual rendered revision and reject stale A/B pairs; CI checks real load counts. Device switches and explicit serial low-memory mode may recreate workers.

- Windows hosted and dedicated GPU runner jobs are execution/packaging-only. Build all Windows CPU C++ binaries and launchers on Linux with the cross SDK; a dedicated GPU host may only consume an explicitly configured prebuilt GPU runtime. Never substitute a Windows compiler when the cross build or approvals fail. Microsoft development SDK files and the full vcpkg development prefix must not be uploaded/cached. Save only reviewed runtime artifacts after actual target-side tests.

- Windows cross SDK: use sdk/windows-toolchain.json and the SHA-256-pinned upstream LLVM distribution (Pixi for other host tools); no system LLVM fallback or compiler/STL version-check suppression. Validate exact sysroot bytes and separate toolchain, dependency, source SDK, runtime, target execution and Inno gates. Manual partial gates do not qualify a runtime. Keep all proprietary development inputs local; only reviewed runtime artifacts and metadata may cross runners. Commit a real resolved Pixi lock, never synthesize one.

- Both Pixi workspace locks are tracked. CI uses Pixi v0.86.0 with PIXI_LOCKED=true; regenerate and commit locks explicitly when changing manifests. Do not restore the one-time lock writer or allow CI to silently resolve a new dependency graph.

- Preserve resource compilation in Windows cross builds: CMake's RC preprocessing does not inherit C/C++ /winsysroot flags. Supply both the pinned MSVC include directory and Windows SDK include directories in CMAKE_RC_FLAGS. Gate 0 must exercise VERSIONINFO and CRT headers. Cross vcpkg uses --keep-going for independent-port diagnostics, but any required failure blocks downstream gates and cache qualification.

- For Windows cross vcpkg port incompatibilities, use exact upstream git-tree overlays with checked patch context; never mutate the pinned registry or disable required dependency features to make a gate pass. On failure preserve the nonzero status, identify direct versus cascaded failures and print bounded compiler/configure diagnostics for every directly failed port. Do not upload proprietary SDK files or raw build trees.

- Use Windows isolated dependency diagnostics for cross-SDK triage: enumerate the actual full resolved vcpkg plan, isolate every target/host port, preserve version and root features, continue independent failures and aggregate exact coverage. Missing reports, mismatched plans and blocked cases must not be reported as successful. Diagnostic-only builds do not replace the integrated qualified runtime pipeline.

- Batch-fix all direct failures from the isolated dependency report. Preserve CPU baseline and TBB/hwloc topology features. Review the cross-only hwloc adapter against upstream Visual Studio source/configuration membership on updates; validate the actual binding at target execution. No Windows compiler fallback.

- Default x64 target ISA is x86-64-v3 by owner decision; never use -march=native or globally require AVX-512. Propagate it to source-built Windows target dependencies, SDKs, launchers, Cycles and native workers; use the target-aware shared CMake CPU policy for native Linux/Intel Mac sources. ARM64 and host tools are unchanged. Gate 0 must assert v3 compiler macros; cache identity must change with ISA policy. Third-party prebuilt binaries retain upstream settings. The legacy MSVC developer path uses /arch:AVX2.

- Native Visual Studio redistributable discovery in InstallRequiredSystemLibraries is not valid on Linux-to-Windows builds. If a pinned upstream port invokes it, guard that include only for cross compilation; retain normal library install rules and the existing centralized release CRT deployment. OpenImageIO, blosc and Cycles use this guard. Do not suppress all CMake errors or disable library features. For cross Cycles builds, use Ninja keep-going and retain nonzero status; do not install incomplete outputs.

- Owner policy: OpenUSD on Windows must select the existing MSVC source implementation for `_MSC_VER` and existing MSVC compiler defaults for CMake `MSVC` (including clang-cl). Keep LLVM's real compiler identity, built-in macros, CMake compiler detection and third-party toolchain unchanged. Do not introduce parallel Clang-only Windows implementations; use upstream MSVC compatibility and prove it.

- For case-mismatched Microsoft SDK files on Linux, use deterministic SDK-only VFS views after validating pinned sysroot bytes: Clang -ivfsoverlay for headers, LLD /vfsoverlay for x64 SDK libraries (explicit and /DEFAULTLIB inputs). Never mutate/re-pin the SDK to accommodate arbitrary spellings. Reject ambiguous case and escaping links; do not upload either overlay or SDK. Preserve project/dependency case sensitivity and existing vcpkg port flags. Gate 0 must compile a mixed-case SDK PCH and link real mixed-case SDK libraries; do not patch each library name separately.

- Keep the minimal verified COFF constructor record layout/retention safeguard, conforming-preprocessor and sanitizer-capability detection. Verify actual constructor/destructor priority and 64-bit math in Windows execution. Retain Ninja keep-going and fail closed on any failure. The MSVC-compatible policy supersedes the earlier per-warning, Clang constructor dispatch and bit-scan patches.
