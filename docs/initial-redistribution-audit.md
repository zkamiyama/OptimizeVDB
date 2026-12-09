# Initial redistribution review — 2026-12-08

Evidence: [successful installer smoke, run 48057985644](https://github.com/zkamiyama/OptimizeVDB/actions/runs/48057985644) at f49e9c185fb2049f7ecac7a8be3d675b2c2f7920. The inventory JSON digest, package report binding, file list and SHA-256 of every collected notice were checked from artifacts 16170940282 (Linux), 16170706242 (macOS), and 16169753210 (Windows).

| Platform | Candidate components | Observed notices | Notice-only candidates | Source/license choice |
| --- | ---: | ---: | ---: | ---: |
| Ubuntu 24.04 | 437 | 563 | 260 | 85 |
| macOS 15 | 337 | 392 | 182 | 54 |
| Windows 2022 | 179 | 334 | 0 | 2 |
| Total (includes overlaps) | 953 | 1289 | 442 | 141 |

These are conservative candidate classifications, not legally approved bundled component counts. The earlier Windows inventory lacked SPDX metadata for target vcpkg ports (94 records); 75 conda records refer to the test environment, not necessarily the installed application. Actual Windows notices include 93 vcpkg copyright files. Boost notices are largely identical. The new CI resolves port metadata against the exact registry/overlay; it does not assume a port with no SPDX field is permissive.

## Blocking findings

- Windows PySide6-Essentials and Shiboken6 6.12.0: observed installed wheel license directories contain a commercial-license reference only. This does not prove commercial-only licensing; public wheel metadata, complete GPL/LGPL terms, precise Qt module and embedded third-party licenses, build provenance and source need confirmation. The upstream project offers community LGPLv3/GPLv3 terms; use the correct grant for the exact binaries. Source indexes: [PySide](https://download.qt.io/official_releases/QtForPython/pyside6/), [Qt](https://download.qt.io/archive/qt/). [Qt obligations](https://www.qt.io/development/open-source-lgpl-obligations).
- Linux/macOS conda packages: missing license texts for some split packages; PyInstaller's embedded modules and relocated DLL/dylib/ELF dependencies require actual attribution, not the complete environment list. Copyleft packages require corresponding source including the relevant recipes and modifications. A source download hash is not proof of completeness. [Conda package metadata](https://docs.conda.io/projects/conda/en/stable/user-guide/concepts/pkg-specs.html), [GPL FAQ](https://www.gnu.org/licenses/gpl-faq.html).
- OpenUSD/OpenSubdiv: actual notices use Tomorrow Open Source Technology License 1.0, not simply Apache-2.0. The OpenUSD notice also lists JSON license material with additional restrictions; determine which code is compiled and whether the actual combination is compatible. [OpenUSD pinned license](https://github.com/PixarAnimationStudios/OpenUSD/blob/2095fafafd033fa23386d7ec6d58c7cc33974518/LICENSE.txt). [Apache 2.0/GPL compatibility](https://www.apache.org/licenses/GPL-compatibility) alone does not decide TOST or JSON compatibility.
- Microsoft: actual runtime has ten SDK-side VC14 DLLs at 14.52.37029.0; the private Python/Qt tree contains additional runtime copies. Microsoft's published terms limit redistribution to validly licensed Visual Studio users and authorized files. Confirm entitlement and actual redistributable provenance or change distribution to require the user's independently obtained runtime. The development SDK is not to be redistributed. [Microsoft redistribution](https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files), [REDIST list](https://learn.microsoft.com/en-us/visualstudio/releases/2026/redistribution).
- Inno Setup: the observed 6.7.1 license text grants use (including commercial use) and redistribution subject to preserving notices, origin and marking modified versions. Retain notices, verify third-party code and commercial licensing requests; no unsupported proprietary grant is assumed. [Official Inno Setup](https://jrsoftware.org/inno-setup).
- Standalone Python, NumPy, Qt, PyInstaller bootloader and embedded libraries are not cleared by the enclosing package's SPDX label.

## Follow-up: Microsoft runtime

The historical inventory above contained private Microsoft runtime DLLs. The selected distribution policy is now to omit them entirely and install the official Microsoft x64 redistributable only when the target system is missing the required versions. The new packaging path rejects direct copies and mangled aliases, including the NumPy wheel's renamed msvcp140 DLL, and records the prerequisite and staging transformation. The next Windows CI must prove the changed package; this historical audit is not evidence that the new installer works or has no remaining VC runtime copies. Microsoft SDK use/transfer conditions and unresolved OSS source/notice obligations are separate.

## Status

No release authorization has been generated. In particular the audit did not obtain or verify all corresponding-source archives; PyPI/source-host access is unavailable from the local analysis environment. The audit CI attempts source verification on an actual runner and produces exact exceptions for further resolution. Do not bypass the RC gate or represent these candidate classifications as legal certification.
