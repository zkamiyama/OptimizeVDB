# Native SDK migration (Windows proof)

The old developer/installer route consumes conda-forge OpenUSD and OpenVDB and flattens selected runtime DLLs. Windows exposed missing core USD resources: conda-forge's PXR_INSTALL_DLL_IN_BIN patch installs them under Library/bin/usd. That omission is corrected in the legacy path during migration.

The new path uses Pixi only for Python, Qt, PyInstaller, CMake, Ninja, Git, tests and the NSIS packaging tool. The C++ SDK is built with the VS 2022 x64 toolset. The vcpkg registry and OpenVDB 13.0.0 / OpenUSD 26.05 source commits are locked in sdk/sources.json and sdk/vcpkg.json. Upstream OpenVDB supplies the NanoVDB headers (CPU builds do not enable CUDA). OpenUSD is a shared-library build with Python disabled, imaging and OpenVDB enabled. Monolithic USD is a separate follow-up experiment because the current Cycles integration links individual USD targets.

## Local build

Open a VS 2022 x64 developer shell in the repository. Run:

    pixi install -e sdk-package
    pixi run -e sdk-package python -m scripts.build_sdk prepare --jobs 2
    pixi run -e sdk-package python -m scripts.build_sdk build --jobs 2
    pixi run -e sdk-package python -m scripts.package --sdk-runtime build/sdk/runtime --installer-smoke

prepare constructs/reuses the dependency SDK and immediately compiles and runs a real USD Stage/schema probe from a relocated temporary directory with system-only + SDK PATH. build compiles the existing optimizer and upstream hdCycles host, stages one native runtime, runs the stage probe again, native roundtrip and Python tests, and the existing full real CPU render proof (including live scene retention). Packaging copies the verified runtime tree instead of reconstructing individual USD manifests, then executes the existing staged and installed NSIS smoke tests. There is no replacement of real render checks.

## Layout and ownership

The app's sdk/ contains the two worker executables, bin/ and lib/ shared libraries, intact lib/usd or bin/usd and plugin/usd resource trees, hydra/ and Cycles runtime resources. Both workers use one SDK DLL namespace and remain separate processes, independent of the GUI/CLI Python/Qt namespace. The compiler redist is selected from VCToolsRedistDir; SDK UCRT forwarders are excluded. Duplicate differing DLLs, Python runtime imports, missing core registrations/schema files and absolute or escaping plugin paths fail closed. A SHA-256 runtime inventory is verified before and after staging.

## Reuse and gates

The dedicated Native SDK proof (Windows) workflow builds once per push, not once per PR event. prepare fingerprints the pinned SDK inputs, compiler binary, Windows SDK, CMake and Ninja. The local SDK and vcpkg binary cache are reused on a matching fingerprint. For remote reuse, a repository owner must first review redistribution terms for the CPU SDK, hdCycles and compiler redistributables, then explicitly enable SDK_CACHE_APPROVED=true. The exact-key SDK cache is saved immediately after the independent stage probe, before building the application. The separately keyed renderer build cache is saved after the full real CPU proof, before packaging, and its inventory must match on reuse. The application runtime tree, installers and vendor GPU toolchains are not uploaded. Normal CI only publishes text reports. Dependency resolution and binary provenance still require Windows runner validation.

This is the first migration stage, not a certified new release path. Existing three-OS CI, CPU proof, installer smoke and RC review gates remain in force. --sdk-runtime explicitly refuses RC publishing until the source-SDK dependency and corresponding-source review is implemented. Linux/macOS SDK builds, a monolithic configuration, GPU backends and final redistribution approval are subsequent gates. No automatic fallback from an incomplete SDK to the legacy runtime.

## Known-good combinations, not dependency roulette

The existing Pixi route passed the complete Windows/Linux/macOS installer matrix on 99648196357b9bb6536e76b3f35ced1365ae057a after restoring the missing Windows USD resource directory. Retain it as the validated baseline; do not replace it with an unproven SDK or add more dependency providers. The source SDK is a bounded proof, not a requirement to reinvent upstream dependency compatibility. Keep the fixed versions unchanged for this repair. OpenUSD 26.05 needs upstream Pixar commit [df1d4a3](https://github.com/PixarAnimationStudios/OpenUSD/commit/df1d4a3af2b7d2922c91f04584bedec58d41f224) with oneTBB 2023.2.0; the checked-in exact backport is applied against the pinned source and is included in the SDK fingerprint. Compile usdVol first, then the full unchanged gates. A future migration must show a complete tested SDK and a maintenance/distribution benefit before retiring the baseline. Prefer one upstream-supported dependency set; no rolling dependency updates in ordinary application changes.

### Deterministic patch application

On b00f8004, Windows CI rejected the checked-in upstream patch in git apply --check --index; the original hunk contexts match the pinned OpenUSD source exactly. CRLF conversion of a patch reproduces this failure with Git, although the failed runner's original bytes were not captured. The repository fixes patch files to LF, the pinned OpenUSD checkout sets repository-local core.autocrlf=false and core.eol=lf, and the apply helper normalizes CRLF bytes without weakening context checks. A real local Git regression test covers a CRLF patch and repeated checkout/apply, including a newly added tracked file. The exact pinned upstream patch is checked and applied before vcpkg bootstrap/dependency installation or OpenVDB compilation on an SDK rebuild. The existing compiler, relocated stage, rendering and installer proofs are unchanged. Legacy CPU and installer workflows also trigger on SDK source/patch changes during migration, so a new SDK candidate is compared against the validated baseline at the same revision.

The Windows package path now uses Inno Setup and the private hash-pinned standalone Python runtime. The experimental source SDK uses three parallel dependency compilation jobs and four worker/renderer compilation jobs on CI; it remains MSVC-built until the cross-toolchain proof is green. See build-pipeline.md for the independent, qualified native artifact workflow.

The hosted native Windows SDK workflow has been replaced by the Linux-to-Windows cross workflow; see [Windows cross-build and target qualification](windows-cross-build.md). Local native build_sdk remains for diagnosis, but is not a hosted Windows compilation job. The source SDK RC approval remains unresolved.

Patch maintenance is now centralized in [patches/manifest.toml](../patches/manifest.toml). The former OpenUSD-specific apply helper and separate Cycles/port patch engines are replaced by [scripts/patches.py](../scripts/patches.py); the CRLF check and actual build gates remain. See [patch maintenance](../patches/README.md).
