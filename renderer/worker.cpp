// Headless Hydra host. No Cycles headers or direct Cycles C++ linkage.
#include <pxr/pxr.h>
#include <pxr/base/gf/camera.h>
#include <pxr/base/gf/frustum.h>
#include <pxr/base/gf/vec3f.h>
#include <pxr/base/gf/matrix4d.h>
#include <pxr/base/gf/rect2i.h>
#include <pxr/base/vt/array.h>
#include <pxr/base/tf/token.h>
#include <pxr/usd/sdf/assetPath.h>
#include <pxr/usd/sdf/types.h>
#include <pxr/usd/usd/stage.h>
#include <pxr/usd/usdGeom/metrics.h>
#include <pxr/usd/usdGeom/tokens.h>
#include <pxr/usd/usdVol/volume.h>
#include <pxr/usd/usdVol/openVDBAsset.h>
#include <pxr/usd/usdShade/material.h>
#include <pxr/usd/usdShade/materialBindingAPI.h>
#include <pxr/usd/usdShade/shader.h>
#include <pxr/usd/usdShade/input.h>
#include <pxr/usd/usdShade/output.h>
#include <pxr/usd/usdLux/domeLight.h>
#include <pxr/imaging/cameraUtil/framing.h>
#include <pxr/imaging/hd/renderBuffer.h>
#include <pxr/imaging/hd/tokens.h>
#include <pxr/usdImaging/usdImagingGL/engine.h>
#include <pxr/usdImaging/usdImagingGL/renderParams.h>
#include <openvdb/io/Stream.h>
#include <nlohmann/json.hpp>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <algorithm>
#include <cmath>
#include <chrono>
#include <thread>
#include <cstdint>
#include <vector>
#include <string>

namespace fs = std::filesystem;
using json = nlohmann::json;
PXR_NAMESPACE_USING_DIRECTIVE

namespace {
const TfToken plugin("HdCyclesPlugin");
void reply(json value) {
    value["schema"] = 1;
    std::cout << "OVDB_RESULT " << value.dump(-1,' ',false,json::error_handler_t::replace) << std::endl;
}
std::string utf8(const fs::path& p) {
    auto s=p.generic_u8string();
    return std::string(s.begin(),s.end());
}
openvdb::FloatGrid::ConstPtr read_grid(const fs::path& path, const std::string& name) {
    std::ifstream input(path,std::ios::binary);
    if(!input) throw std::runtime_error("Cannot open VDB");
    openvdb::io::Stream reader(input,false);
    auto grids=reader.getGrids();
    openvdb::FloatGrid::ConstPtr result;
    for(const auto& grid:*grids) {
        if(grid->getName()!=name) continue;
        if(result || !grid->isType<openvdb::FloatGrid>())
            throw std::runtime_error("Expected one FloatGrid named "+name);
        result=openvdb::gridConstPtrCast<openvdb::FloatGrid>(grid);
    }
    if(!result) throw std::runtime_error("Grid not found: "+name);
    if(!result->transform().isLinear())
        throw std::runtime_error("Nonlinear grid transform unsupported in preview");
    return result;
}
json bounds(const fs::path& file,const std::string& name) {
    auto grid=read_grid(file,name);
    auto b=grid->evalActiveVoxelBoundingBox();
    if(b.empty()) throw std::runtime_error("Empty grid: "+name);
    openvdb::Vec3d lo(std::numeric_limits<double>::infinity());
    openvdb::Vec3d hi(-std::numeric_limits<double>::infinity());
    for(int n=0;n<8;++n) {
        openvdb::Vec3d p;
        for(int k=0;k<3;++k) p[k]=n&(1<<k)?double(b.max()[k])+0.5:double(b.min()[k])-0.5;
        auto w=grid->indexToWorld(p);
        for(int k=0;k<3;++k) { lo[k]=std::min(lo[k],w[k]); hi[k]=std::max(hi[k],w[k]); }
    }
    return {{"min",{lo[0],lo[1],lo[2]}},{"max",{hi[0],hi[1],hi[2]}}};
}

UsdImagingGLEngine::Parameters engine_params() {
    UsdImagingGLEngine::Parameters p;
    p.rendererPluginId=plugin;
    // Disable Hgi/GL presentation, NOT the delegate's compute backend.
    p.gpuEnabled=false;
    return p;
}
void verify_engine(UsdImagingGLEngine& engine) {
    if(engine.GetCurrentRendererId()!=plugin)
        throw std::runtime_error("hdCycles plugin not loaded; check PXR_PLUGINPATH_NAME");
    engine.SetEnablePresentation(false);
}
std::vector<std::string> strings(UsdImagingGLEngine& e,const char* key) {
    const auto v=e.GetRendererSetting(TfToken(key));
    if(!v.IsHolding<VtArray<std::string>>())
        throw std::runtime_error(std::string("Missing hdCycles capability: ")+key);
    const auto& a=v.UncheckedGet<VtArray<std::string>>();
    return {a.begin(),a.end()};
}
json devices() {
    UsdImagingGLEngine engine(engine_params());
    verify_engine(engine);
    const auto available=strings(engine,"optimizevdb:available_backends");
    json detected=json::array();
    for(const auto& backend:available)
        detected.push_back({{"id",backend},{"backend",backend},{"name",backend},
                            {"driver_ok",true},{"display_device",false}});
    return {{"compiled",strings(engine,"optimizevdb:compiled_backends")},
            {"devices",detected},{"renderer","hdCycles"}};
}
void setting(UsdImagingGLEngine& e,const char* key,const VtValue& v) {
    e.SetRendererSetting(TfToken(key),v);
}
void add_field(const UsdStageRefPtr& stage,const UsdVolVolume& vol,
               const fs::path& path,const std::string& actual,const char* name) {
    const auto fieldPath=vol.GetPath().AppendChild(TfToken(name));
    auto field=UsdVolOpenVDBAsset::Define(stage,fieldPath);
    field.CreateFilePathAttr(VtValue(SdfAssetPath(utf8(fs::absolute(path)))));
    field.CreateFieldNameAttr(VtValue(TfToken(actual)));
    if(!vol.CreateFieldRelationship(TfToken(name),fieldPath))
        throw std::runtime_error("Unable to bind VDB field");
}
UsdStageRefPtr make_stage(const fs::path& source,const json& r) {
    auto stage=UsdStage::CreateInMemory();
    UsdGeomSetStageUpAxis(stage,UsdGeomTokens->z);
    UsdGeomSetStageMetersPerUnit(stage,1.0);
    auto vol=UsdVolVolume::Define(stage,SdfPath("/Volume"));
    add_field(stage,vol,source,r.value("density_grid",std::string("density")),"density");
    const float blackbody=r.value("blackbody",0.f);
    if(blackbody>0)
        add_field(stage,vol,source,r.value("temperature_grid",std::string("temperature")),"temperature");
    const auto material=UsdShadeMaterial::Define(stage,SdfPath("/Material"));
    auto shader=UsdShadeShader::Define(stage,SdfPath("/Material/VolumeShader"));
    shader.CreateIdAttr(VtValue(TfToken("cycles_principled_volume")));
    shader.CreateInput(TfToken("density_attribute"),SdfValueTypeNames->String).Set(std::string("density"));
    shader.CreateInput(TfToken("density"),SdfValueTypeNames->Float).Set(r.value("density",1.f));
    shader.CreateInput(TfToken("color"),SdfValueTypeNames->Color3f).Set(GfVec3f(.65f));
    shader.CreateInput(TfToken("color_attribute"),SdfValueTypeNames->String).Set(std::string());
    shader.CreateInput(TfToken("blackbody_intensity"),SdfValueTypeNames->Float).Set(blackbody);
    shader.CreateInput(TfToken("temperature_attribute"),SdfValueTypeNames->String).Set(std::string("temperature"));
    auto output=shader.CreateOutput(TfToken("volume"),SdfValueTypeNames->Token);
    if(!material.CreateVolumeOutput(TfToken("cycles")).ConnectToSource(output) ||
       !UsdShadeMaterialBindingAPI::Apply(vol.GetPrim()).Bind(material))
        throw std::runtime_error("Unable to bind volume material");
    auto dome=UsdLuxDomeLight::Define(stage,SdfPath("/Dome"));
    dome.CreateIntensityAttr(VtValue(.25f));
    dome.CreateColorAttr(VtValue(GfVec3f(1.f)));
    return stage;
}
void write_frame(const fs::path& output,HdRenderBuffer& buffer,int width,int height,int percent=-1) {
    if(buffer.GetFormat()!=HdFormatFloat32Vec4 ||
       buffer.GetWidth()!=unsigned(width) || buffer.GetHeight()!=unsigned(height))
        throw std::runtime_error("Unexpected Hydra AOV format or dimensions");
    buffer.Resolve();
    const auto* data=static_cast<const float*>(buffer.Map());
    if(!data) throw std::runtime_error("Cannot map Hydra color AOV");
    // Release mapped storage before disk I/O. A/B each own their own buffer.
    std::vector<float> pixels;
    try {
        pixels.assign(data,data+size_t(width)*height*4);
    } catch(...) { buffer.Unmap(); throw; }
    buffer.Unmap();
    const auto next=fs::path(output).concat(".next");
    std::ofstream f(next,std::ios::binary|std::ios::trunc);
    if(percent>=0) {
        const uint32_t header=uint32_t(percent);
        f.write(reinterpret_cast<const char*>(&header),sizeof(header));
    }
    for(int y=height-1;y>=0;--y)
        f.write(reinterpret_cast<const char*>(pixels.data()+size_t(y)*width*4),
                std::streamsize(width*4*sizeof(float)));
    f.close();
    if(!f) throw std::runtime_error("Failed writing Hydra AOV");
    fs::rename(next,output);
}
void render(const fs::path& source,const fs::path& output,const json& r) {
    const int w=r.at("width"),h=r.at("height"),samples=r.at("samples");
    if(w<1||h<1||w>2048||h>2048||samples<1||samples>4096)
        throw std::runtime_error("Invalid render budget");
    if(fs::exists(output)||fs::is_symlink(output)) throw std::runtime_error("Output exists");
    auto stage=make_stage(source,r);
    UsdImagingGLEngine engine(engine_params());
    verify_engine(engine);
    const auto requested=r.at("device").get<std::string>();
    const auto actual=engine.GetRendererSetting(TfToken("cycles:device"));
    if(!actual.IsHolding<TfToken>() || actual.UncheckedGet<TfToken>().GetString()!=requested)
        throw std::runtime_error("hdCycles backend selection failed: "+requested);
    setting(engine,"cycles:samples",VtValue(samples));
    setting(engine,"cycles:integrator:seed",VtValue(r.value("seed",12345)));
    setting(engine,"cycles:integrator:use_adaptive_sampling",VtValue(false));
    setting(engine,"cycles:integrator:use_denoise",VtValue(false));
    setting(engine,"cycles:integrator:max_volume_bounce",VtValue(4));
    setting(engine,"stageMetersPerUnit",VtValue(1.0));
    setting(engine,"stageUpAxis",VtValue(UsdGeomTokens->z));
    auto m=r.at("camera").get<std::vector<double>>();
    if(m.size()!=12||!std::all_of(m.begin(),m.end(),[](double x){return std::isfinite(x);}))
        throw std::runtime_error("Invalid camera");
    GfVec3d eye(m[3],m[7],m[11]),forward(m[2],m[6],m[10]),up(m[1],m[5],m[9]);
    const auto view=GfMatrix4d(1.0).SetLookAt(eye,eye+forward,up);
    GfCamera camera;
    camera.SetTransform(view.GetInverse());
    camera.SetPerspectiveFromAspectRatioAndFieldOfView(double(w)/h,45.0,GfCamera::FOV_VERTICAL);
    engine.SetCameraState(view,camera.GetFrustum().ComputeProjectionMatrix());
    engine.SetFraming(CameraUtilFraming(GfRect2i(GfVec2i(0),w,h)));
    engine.SetRenderBufferSize(GfVec2i(w,h));
    if(!engine.SetRendererAov(HdAovTokens->color))
        throw std::runtime_error("No Hydra color AOV");
    UsdImagingGLRenderParams params;
    params.frame=UsdTimeCode::Default();
    params.colorCorrectionMode=TfToken("disabled");
    params.gammaCorrectColors=false;
    params.enableSceneMaterials=true;
    params.enableSceneLights=true;
    params.enableLighting=true;
    auto mailbox=fs::path(output).concat(".progress");
    auto last=std::chrono::steady_clock::now();
    const auto started=last;
    int snapshots=0;
    while(true) {
        engine.Render(stage->GetPseudoRoot(),params);
        auto stats=engine.GetRenderStats();
        auto err=stats.find("optimizevdb:error");
        if(err!=stats.end() && err->second.IsHolding<std::string>() &&
           !err->second.UncheckedGet<std::string>().empty())
            throw std::runtime_error(err->second.UncheckedGet<std::string>());
        auto* buffer=engine.GetAovRenderBuffer(HdAovTokens->color);
        if(engine.IsConverged()) {
            if(!buffer) throw std::runtime_error("Converged without a color AOV");
            write_frame(output,*buffer,w,h);
            break;
        }
        const auto now=std::chrono::steady_clock::now();
        // One bounded mailbox per worker; no new Cycles session per sample.
        auto it=stats.find("fractionDone");
        const double progress=it==stats.end()?0.0:it->second.GetWithDefault<double>(0.0);
        if(buffer && progress>0 && now-last>=std::chrono::milliseconds(100) && !fs::exists(mailbox)) {
            write_frame(mailbox,*buffer,w,h,std::clamp(int(progress*100),0,99));
            ++snapshots;
            last=now;
        }
        if(now-started>std::chrono::minutes(15)) throw std::runtime_error("Hydra render timed out");
        std::this_thread::sleep_for(std::chrono::milliseconds(30));
    }
    reply({{"samples",samples},{"width",w},{"height",h},{"device",requested},
           {"renderer","hdCycles"},{"snapshots",snapshots}});
}
template<typename Char> int run(int argc,Char** argv) {
    try {
        openvdb::initialize();
        if(argc==2 && fs::path(argv[1])=="devices") reply(devices());
        else if(argc==4 && fs::path(argv[1])=="bounds")
            reply(bounds(fs::path(argv[2]),utf8(fs::path(argv[3]))));
        else if(argc==5 && fs::path(argv[1])=="render") {
            std::ifstream config{fs::path(argv[4])};
            if(!config) throw std::runtime_error("Cannot read render request");
            json r; config>>r; render(fs::path(argv[2]),fs::path(argv[3]),r);
        } else throw std::runtime_error("Usage: devices | bounds VDB GRID | render VDB RGBA REQUEST.json");
        return 0;
    } catch(const std::exception& error) {
        std::cerr<<error.what()<<std::endl; return 1;
    }
}
}
#ifdef _WIN32
int wmain(int argc,wchar_t** argv){return run(argc,argv);}
#else
int main(int argc,char** argv){return run(argc,argv);}
#endif
