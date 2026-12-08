// Verify real OpenUSD schema/file-format registration before compiling Cycles.
#include <pxr/pxr.h>
#include <pxr/base/arch/attributes.h>
#include <pxr/base/arch/math.h>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <pxr/base/tf/errorMark.h>
#include <pxr/base/tf/dl.h>
#include <pxr/base/tf/registryManager.h>
#include <pxr/base/tf/type.h>
#include <pxr/base/arch/library.h>
#include <filesystem>
#include <pxr/usd/sdf/fileFormat.h>
#include <pxr/usd/sdf/layer.h>
#include <pxr/usd/usd/stage.h>
#include <pxr/usd/usdGeom/metrics.h>
#include <pxr/usd/usdVol/volume.h>
#include <pxr/usd/usdVol/openVDBAsset.h>
#include <pxr/usd/usdShade/material.h>
#include <pxr/usd/usdShade/shader.h>
#include <pxr/usd/usdLux/domeLight.h>
#include <iostream>
#include <string>

PXR_NAMESPACE_USING_DIRECTIVE

// POD state is valid even before C++ dynamic initialization. Check the
// real upstream registration macros, priorities and shutdown execution.
static int ctor_trace;
static int dtor_trace;
static bool stage_ready;
ARCH_CONSTRUCTOR(ovdb_arch_ctor_late, 20) { ctor_trace = ctor_trace * 10 + 2; }
ARCH_CONSTRUCTOR(ovdb_arch_ctor_early, 10) { ctor_trace = ctor_trace * 10 + 1; }
ARCH_DESTRUCTOR(ovdb_arch_dtor_early, 10) {
    dtor_trace = dtor_trace * 10 + 1;
    if (stage_ready) {
        if (dtor_trace != 21) std::abort();
        std::fputs("OVDB_SDK_ARCH_INIT_OK\n", stdout);
        std::fflush(stdout);
    }
}
ARCH_DESTRUCTOR(ovdb_arch_dtor_late, 20) { dtor_trace = dtor_trace * 10 + 2; }

int main(int argc, char** argv) {
    if (ctor_trace != 12) {
        std::cerr << "OpenUSD constructor priority/retention failure: " << ctor_trace << std::endl;
        return 7;
    }
    for (unsigned bit = 0; bit < 64; ++bit) {
        volatile uint64_t value = uint64_t{1} << bit;
        if (ArchCountTrailingZeros(value) != static_cast<int>(bit)) {
            std::cerr << "OpenUSD 64-bit trailing-zero failure at bit " << bit << std::endl;
            return 8;
        }
    }
    TfErrorMark errors;
    std::cerr << "SDK probe: Sdf file format" << std::endl;
    if (!SdfFileFormat::FindByExtension("usda")) return 2;
    std::cerr << "SDK probe: UsdStage::CreateInMemory" << std::endl;
    auto stage = UsdStage::CreateInMemory();
    if (!stage) return 3;
    std::cerr << "SDK probe: schema definitions" << std::endl;
    UsdGeomSetStageMetersPerUnit(stage, 1.0);
    auto volume = UsdVolVolume::Define(stage, SdfPath("/Volume"));
    auto field = UsdVolOpenVDBAsset::Define(stage, SdfPath("/Volume/density"));
    auto material = UsdShadeMaterial::Define(stage, SdfPath("/Material"));
    auto shader = UsdShadeShader::Define(stage, SdfPath("/Material/Shader"));
    auto dome = UsdLuxDomeLight::Define(stage, SdfPath("/Dome"));
    if (!volume || !field || !material || !shader || !dome ||
        !field.GetFilePathAttr() || !dome.GetIntensityAttr()) return 4;
    std::string text;
    if (!stage->GetRootLayer()->ExportToString(&text) ||
        text.find("def Volume") == std::string::npos ||
        text.find("def OpenVDBAsset") == std::string::npos) return 5;
    if (!errors.IsClean()) {
        for (const auto& error : errors) std::cerr << error.GetCommentary() << std::endl;
        return 6;
    }
    // The stage/core DLLs are already loaded, so TfType has subscribed.
    // Keep the declared handles across the late DLL load; do not resubscribe
    // or explicitly flush the registry after loading (that would mask the bug).
    TfRegistryManager::GetInstance().SubscribeTo<TfType>();
    const TfType first = TfType::Declare("OvdbLateRegistryProbeA");
    const TfType second = TfType::Declare("OvdbLateRegistryProbeB");
    if (first.GetFactory<TfType::FactoryBase>() || second.GetFactory<TfType::FactoryBase>())
        return 9;
    if (argc < 1) return 10;
    const auto dll = std::filesystem::absolute(std::filesystem::u8path(argv[0]))
        .parent_path() / "ovdb-usd-registry-probe.dll";
    std::string loadError;
    if (!TfDlopen(dll.u8string(), ARCH_LIBRARY_NOW, &loadError)) {
        std::cerr << "Late OpenUSD registry DLL could not load: " << loadError << std::endl;
        return 10;
    }
    if (!first.GetFactory<TfType::FactoryBase>() || !second.GetFactory<TfType::FactoryBase>()) {
        std::cerr << "Late OpenUSD registry DLL did not publish both TfType factories" << std::endl;
        return 11;
    }
    if (!errors.IsClean()) {
        for (const auto& error : errors) std::cerr << error.GetCommentary() << std::endl;
        return 12;
    }
    // Keep the DLL loaded: its registered C++ types/factories are still live.
    std::cout << "OVDB_SDK_LATE_REGISTRY_OK" << std::endl;
    stage_ready = true;
    std::cout << "OVDB_SDK_STAGE_OK" << std::endl;
    return 0;
}
