// Verify real OpenUSD schema/file-format registration before compiling Cycles.
#include <pxr/pxr.h>
#include <pxr/base/tf/errorMark.h>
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

int main() {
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
    std::cout << "OVDB_SDK_STAGE_OK" << std::endl;
    return 0;
}
