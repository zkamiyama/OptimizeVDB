# Windows cross-build and target qualification

## Pipeline

Linux (Ubuntu 24.04, LLVM 18, clang-cl/lld-link, CMake/Ninja, pinned vcpkg registry) now builds all Windows x64 CPU C++ binaries. The fixed upstream OpenVDB 13, OpenUSD 26.05 (Python off), hdCycles, optimizer, Hydra host, USD Stage probe, native roundtrip and both launchers share the MSVC ABI. No Windows executable is executed by the Linux builder.

Host triplet: x64-linux. Target triplet: ovdb-x64-windows-clang. The vcpkg registry, source pins and existing compatibility patches remain fixed. xwin 0.10.0 is pinned by its release archive SHA-256. The exact Microsoft CRT/SDK files resolved from the manifest and compiler binaries are hashed into the build identity; the moving Microsoft manifest itself is not yet pinned by version. The local Microsoft development SDK and vcpkg development prefix are never uploaded or remotely cached. The pinned opengl port copies some Windows SDK headers/import libraries into its local package, so do not cache the whole vcpkg install directory.

The Linux producer seals a runtime-only artifact, including test binaries and launchers. It validates PE/x64 format, USD resource manifests and file inventory. It labels the result compiled-awaiting-windows, never qualified merely because it linked. On Windows the consumer validates the exact archive hash, source identity, inventory and PE architecture, adds a compatible redistributable VC runtime, and checks dependency closure using actual System32. It runs the independent USD Stage probe, C++ roundtrip, complete Python suite, synthetic benchmark and actual CPU volume render with live Hydra field-load checks. Inno Setup consumes the prebuilt launchers and hash-pinned Python runtime. Staged and actual Unicode-path installation/launch/uninstall smoke remain mandatory.

Normal CI and Standalone Cycles CPU proof run Linux and macOS only; the Windows equivalents are consolidated in Development installer smoke / windows-cross (reusable Native SDK proof workflow). The Windows runner never runs CMake, Ninja, cl.exe or clang-cl. The dedicated manual Windows GPU acceptance runner consumes a separately built and validated SDK runtime, configured by OPTIMIZEVDB_GPU_RUNTIME; cross-building GPU backends is not qualified.

## Required owner setup

This repository is public. Before running the Windows cross pipeline, review the Microsoft Visual Studio Build Tools/Windows SDK terms (xwin downloads directly from Microsoft) and the licenses/redistribution terms of the runtime-only artifact. Set repository Actions variables WINDOWS_SDK_ACCEPT_LICENSE=true and SDK_CACHE_APPROVED=true only when that review is complete. The workflow fails explicitly if either approval is missing; it never accepts licenses for the owner or falls back to a Windows compiler. These flags are distinct from RC redistribution approval. No Windows SDK headers/import libraries, GPU development SDKs or installer are uploaded.

## Reuse

The exact-key cross-OS Actions cache stores only the runtime-only artifact and bound successful Windows qualification report. Save occurs after target render and Inno installation pass. Restore verifies the manifest, source/target, all bytes and prior qualification; the target gate reruns even on a cache hit. App-only changes do not rebuild native C++ when the exact key hits. A change to native source, dependency registry, tool lock, compiler or resolved Microsoft SDK conservatively invalidates the runtime cache; the development SDK is not remotely reused across different native keys in this initial migration.

For packaging-only reuse, run Package qualified native runtime with runner windows-2022, successful producer run ID and attempt, native key and archive SHA-256 from that run's cross qualification report (render.cross_archive_sha256). It retrieves the exact runtime-only artifact, checks its producer and current native sources, repeats Windows qualification, and creates/tests Inno without running a compiler or downloading xwin. Artifacts are retained 30 days; remote caches are subject to GitHub eviction. The installer remains local to the job until release review.

## Qualification and release

This is a new cross-build path, not a statement that every vcpkg port already cross-compiles or that the SDK passed on Windows. The Windows source SDK remains development-only: RC fails closed until the updated dependency/source/relinking review and evidence schema are implemented. Linux/macOS ordinary quality gates are unchanged. The previous Linux Clang/mold renderer devices crash and the installed Unicode-path Windows plugin discovery failure remain real regression gates. A UTF-8 application manifest on the Windows executables is a candidate fix for narrow OpenUSD path handling; actual Unicode-path smoke must prove it. Linux crash diagnostics now also replay devices/bounds under gdb. Do not treat diagnostics as a fix.

Branch protection may need to replace the previous separate Windows build/test job names with the consolidated Windows execution/packaging check. Do not merge a failing or approval-blocked cross run.
