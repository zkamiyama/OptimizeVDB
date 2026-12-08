# Build and packaging pipeline

The existing native dependency stack remains the qualification baseline. This migration changes the build and installer layers, not the OpenVDB optimization semantics or Hydra renderer protocol.

## Build

Pixi installs the target dependency environment and compiler activation scripts. Linux uses Clang with the conda target sysroot/libstdc++ ABI and mold (resolved in the 2.40–3.x range), with local sccache. Windows CPU builds use native Clang-cl and LLD with the runner's MSVC SDK. macOS stays on its native Apple toolchain. Set OPTIMIZEVDB_FAST_BUILD=1 to explicitly select the fast configuration; OPTIMIZEVDB_BUILD_JOBS defaults to the host CPU count capped at four. The separate source-built Windows SDK still uses MSVC; its dependency build uses three jobs and its workers use four. GPU toolchains remain separate.

Development installer smoke resolves both Pixi locks and fingerprints the compiler/linker, build flags, native C++ source, Cycles pin/patches and runtime staging code. On a cache miss it builds and qualifies native/ and renderer/ in a standalone install tree, including all OpenUSD plugin resources. The qualification runs actual VDB optimization, lossless comparisons, CPU rendering, zero-density control and persistent scene-index field-load checks from the relocated tree. All files and evidence are covered by SHA-256 inventory. A cache hit verifies the exact identity and repeats real CPU proof. Changing only app Python or the installer does not change native source inputs. The current Pixi lock includes more than native dependencies; changes to that lock conservatively invalidate the native bundle.

The repository is public. Set SDK_CACHE_APPROVED=true only after reviewing the actual binary redistribution terms (including MSVC runtime, Qt and dependencies); otherwise cache restore/save and binary artifact upload remain disabled. Normal CI still tests all target OSs and publishes reports only. Approved qualified-native artifacts are versioned by content identity and retained for 30 days. They are not public product releases.

## Windows

The installer is built using ISCC (Inno Setup 6/7), available on the Windows runner. The Python runtime is a SHA-256-pinned Python Build Standalone 3.12.16 archive plus hash-pinned PySide6 Essentials, shiboken6, NumPy and psutil wheels. No pip/uv/network is used at install or launch time. The Windows application is shipped as regular Python modules, started in isolated mode by two small Clang-cl/LLD executables. Python, app code and native workers are separate. Runtime inventories and a real private Python/Qt startup test are required before packaging. The Inno installer is tested at a temporary nondefault path and then uninstalled. The migration deliberately requires uninstalling an existing payload before installing a new one; no in-place upgrade semantics have been qualified. --legacy-windows is an explicit development fallback only. RC requires an additional reviewed Python runtime lock.

    pixi run -e package python -m scripts.native_bundle prepare
    pixi run -e package python -m scripts.native_bundle prove
    pixi run -e package python -m scripts.package --native-bundle build/qualified-native --installer-smoke

The native bundle can be moved to a target packaging host. See the packaging-only workflow for consuming an approved artifact rather than compiling native code again. Both Windows and macOS require real target-side testing; current macOS packaging still expands the pkg rather than performing a complete clean install. Python freezing is retained on Linux/macOS until their standalone Python and Qt relocation are qualified.

## Remaining cross-build work

The Linux Clang-cl / lld-link toolchain is a separate MSVC-ABI cross-compilation entrypoint for an explicitly supplied legal Windows SDK and an already-qualified Windows C++ dependency prefix. It does not download or redistribute Microsoft SDK headers or libraries. Cross compilation of the full OpenUSD/hdCycles stack and GPU SDKs has not been validated; keep native builds until it passes actual Windows execution. macOS uses native Apple Clang rather than moving the Apple SDK onto Linux.

The current changes do not authorize release, commercial licensing, or cache upload. Review the Inno Setup license/support terms and all third-party wheel/source obligations before publishing.

### Packaging-only workflow

After an approved successful Development installer smoke run, open Package qualified native runtime, select the target runner, and supply the producer run ID, native key and SHA-256 of its native-bundle.json (from the report artifact). The consumer checks the producing workflow and success status, exact manifest hash, inventory, target, recorded locks and current native/staging source inputs. It repeats real CPU rendering and installer smoke. No full C++ SDK or renderer compilation is performed; Windows only compiles the small application launchers. Use the exact archive, which retains executable permissions. The workflow does not publish installers.

The experimental `sdk/toolchains/windows-clang.cmake` accepts a separately supplied xwin-style sysroot and Windows x64 development SDK. For a first launcher cross-build on Linux with LLVM installed:

```sh
cmake -S packaging/launcher -B build/cross-launcher -G Ninja \\
  -DCMAKE_TOOLCHAIN_FILE="$PWD/sdk/toolchains/windows-clang.cmake" \\
  -DOVDB_XWIN_ROOT=/path/to/authorized/xwin -DCMAKE_BUILD_TYPE=Release
cmake --build build/cross-launcher --parallel 4
````

This is an entrypoint, not a qualified cross build; actual Windows execution and OpenVDB/OpenUSD/hdCycles cross dependency builds remain required.

## Windows cross-host migration

The normal Windows path has moved to Linux cross compilation and a Windows execution-only consumer. [Windows cross-build and target qualification](windows-cross-build.md) supersedes the previous Windows-native build and manual toolchain examples above. The former Windows package-only path now consumes the cross artifact, not a legacy native bundle. The development SDK's old native MSVC entrypoints remain usable for local diagnosis only; hosted Windows jobs do not call them.

## Linux OpenUSD C++ ABI contract

The first Clang/mold migration compiled successfully but crashed inside hdCycles GetSessionParams at the first lookup in HdRenderSettingsMap. OpenUSD 26.05 arch/defines.h enables ARCH_HAS_GNU_STL_EXTENSIONS only for Linux GCC; tf/hashmap.h selects __gnu_cxx::hash_map under that macro and std::unordered_map otherwise. Conda-forge Linux OpenUSD uses gxx. Merely sharing libstdc++ is insufficient: a consumer using Clang must match the public OpenUSD layout. For the Linux Pixi USD SDK only, apply ARCH_HAS_GNU_STL_EXTENSIONS=1 across the whole Cycles tree when the compiler is Clang. Leave Windows cross and Apple native SDKs unchanged. Before the full build, compile and execute the actual shared-library HdRenderDelegate settings ABI probe (construct/copy/read/write across the boundary). Keep real hdCycles CPU/installed smoke gates unchanged. Local GCC/Clang layout reproduction gave 40/56 bytes before the definition and 40/40 after it; actual OpenUSD qualification remains required.
