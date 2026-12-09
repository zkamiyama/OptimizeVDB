# Distribution and real-device acceptance

## Build an unsigned development installer

1. Install Pixi. Windows requires Visual Studio C++ Build Tools and Windows SDK (x64 developer shell); macOS needs Xcode tools. Linux package baseline is Ubuntu 24.04.
2. Run `pixi run --manifest-path renderer/pixi.toml build`.
3. Run `pixi run -e package package`. The installer and SHA-256 report appear in dist/.
4. On a disposable machine, use `pixi run -e package package --installer-smoke` for a relocated payload test. Windows performs a silent install/uninstall; macOS expands the pkg and tests the contained app; Linux installs the actual DEB using APT inside a clean Ubuntu 24.04 container. Actual macOS Installer testing on clean machines remains a stable release gate.

| OS | Format | Install layout |
|---|---|---|
| Windows x64 | NSIS setup.exe | LocalAppData/Programs/OptimizeVDB/payload |
| Linux x64 | deb | /opt/optimizevdb; desktop entry and /usr/bin/optimizevdb |
| macOS | pkg | /Applications/OptimizeVDB.app |

The package uses PyInstaller onedir, a windowed GUI and a console CLI sharing the same Python/Qt payload, plus separate native worker and renderer runtime dependency closures. The renderer also includes hdCycles and USD plugin manifests/resources and their dynamically loaded libraries; the installer smoke must prove discovery after relocation. There is no per-launch self-extraction. GPU SDKs and compilers are not bundled. The installer is explicitly unsigned; macOS local ad-hoc signatures are not notarization.

## GPU matrix

| Backend | Windows | Linux | macOS |
|---|---|---|---|
| CPU | hosted build/smoke | hosted build/smoke | hosted build/smoke |
| CUDA | manual GPU runner | manual GPU runner | unsupported |
| OptiX | manual GPU runner | manual GPU runner | unsupported |
| HIP | manual GPU runner | manual GPU runner | unsupported |
| oneAPI | manual GPU runner | manual GPU runner | unsupported |
| Metal | unsupported | unsupported | manual GPU runner |

The GPU workflow requires an already provisioned runner labeled self-hosted, optimizevdb-gpu, OS and backend. Do not attach untrusted public-PR jobs to self-hosted machines. Install compatible vendor drivers/toolchains before dispatch; no paid runner or private secret is configured. CUDA nvcc/cudart/nvrtc can be isolated using the optional Pixi cuda environment (`pixi run --manifest-path renderer/pixi.toml -e cuda build --backends CPU CUDA`), subject to actual dependency solving and upstream version support. Current HIP, OptiX headers and oneAPI toolchains may require official vendor SDKs. The renderer build accepts additional CMake options for SDK paths. Feature availability is only proved by the actual device render. No GPU hardware has yet been validated.

## Release gate

The GitHub repository is public. Do not upload installer payloads or GPU SDKs, or create public GitHub releases until the checked-in evidence policy establishes compliance for bundled Qt/PyInstaller/OpenUSD/Cycles/OpenVDB and transitive dependencies. GPLv3 is already selected. No separate per-release owner approval variable is required. Dependency JSON and lock files are evidence for review, not a finished SBOM or redistribution clearance. CPU package CI uploads only reports/dependency metadata. Signing and macOS notarization require owner-provided credentials and approval. No signing keys are requested or created.

Real EmberGen cache benchmarks, supported DCC versions, actual clean-machine installation and hardware tests are mandatory before stable distribution.

## CI cost control

Normal optimizer changes run the short core/GUI CI. The longer Hydra CPU workflow runs for renderer-source/protocol changes. The installer workflow runs for packaging, pinned renderer dependency and package-manifest changes or manual dispatch; it builds the renderer once per OS and reuses the native build for render and packaged-app smoke. Long workflow jobs finish their running revision rather than being killed at every push. Before release, use the [RC release workflow](rc-release.md), which reruns all three CI gates on the exact candidate revision (a passing older SHA is not sufficient).
