from scripts import build_sdk


def test_openusd_tbb_backport_precedes_compile():
    # Guard the specific upstream backport, including the installed header.
    patch = build_sdk.SPEC / "patches/openusd-26.05-tbb-version.patch"
    text = patch.read_text(encoding="utf-8")
    assert "+        workTBB/tbb_version.h" in text
    assert '+#include "pxr/base/work/workTBB/tbb_version.h"' in text
    assert "+#include <tbb/version.h>" in text
    assert '+#error "TBB version macro TBB_INTERFACE_VERSION_MAJOR not found"' in text


def test_configure_builds_affected_target_before_full_build(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(build_sdk, "run", lambda *args, **kwargs: calls.append(args))
    build_sdk.configure(tmp_path, tmp_path / "src", "usd-build", 2, [],
                        first_targets=("usdVol",))
    assert calls[1][-2:] == ("--target", "usdVol")
    assert calls[2] == ("cmake", "--build", tmp_path / "usd-build", "--parallel", "2")
    assert calls[3] == ("cmake", "--install", tmp_path / "usd-build")
