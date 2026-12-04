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
#include <pxr/usd/sdf/layer.h>
#include <pxr/usd/sdf/types.h>
#include <pxr/usd/usd/stage.h>
#include <pxr/usd/usdGeom/metrics.h>
#include <pxr/usd/usdGeom/camera.h>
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
#include <openvdb/openvdb.h>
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
#include <cstdlib>
#include <vector>
#include <string>
#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <cstdio>
#include <cstring>
#endif

namespace fs = std::filesystem;
using json = nlohmann::json;
PXR_NAMESPACE_USING_DIRECTIVE

namespace {
const TfToken plugin("HdCyclesPlugin");
bool trace_enabled() {
    const char* value=std::getenv("OPTIMIZEVDB_TRACE_RENDER");
    return value && std::string(value)=="1";
}
void trace_phase(const char* phase) {
    if(trace_enabled()) std::cerr<<"OVDB_PHASE "<<phase<<std::endl;
}
#ifdef _WIN32
// Diagnostic only: retain normal exception handling and the actual exit code.
// Raw module-relative addresses remain useful even on runners without CDB.
void crash_line(const char* line) {
    DWORD written=0;
    const HANDLE handle=GetStdHandle(STD_ERROR_HANDLE);
    if(handle && handle!=INVALID_HANDLE_VALUE)
        WriteFile(handle,line,static_cast<DWORD>(std::strlen(line)),&written,nullptr);
}
void crash_address(const char* label,void* address) {
    HMODULE module=nullptr;
    char path[MAX_PATH]={};
    if(GetModuleHandleExA(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                         GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                         reinterpret_cast<LPCSTR>(address),&module)) {
        GetModuleFileNameA(module,path,MAX_PATH-1);
    }
    char line[1024]={};
    const auto offset=reinterpret_cast<uintptr_t>(address)-reinterpret_cast<uintptr_t>(module);
    std::snprintf(line,sizeof(line),"OVDB_EXCEPTION %s %p %s+0x%llx\n",
                  label,address,path,static_cast<unsigned long long>(offset));
    crash_line(line);
}
LONG CALLBACK report_exception(EXCEPTION_POINTERS* info) {
    const DWORD code=info->ExceptionRecord->ExceptionCode;
    if(code!=EXCEPTION_BREAKPOINT && code!=EXCEPTION_ACCESS_VIOLATION &&
       code!=EXCEPTION_ILLEGAL_INSTRUCTION)
        return EXCEPTION_CONTINUE_SEARCH;
    static volatile LONG active=0;
    if(InterlockedCompareExchange(&active,1,0)!=0) return EXCEPTION_CONTINUE_SEARCH;
    char line[96]={};
    std::snprintf(line,sizeof(line),"OVDB_EXCEPTION code=0x%08lx\n",static_cast<unsigned long>(code));
    crash_line(line);
    crash_address("fault",info->ExceptionRecord->ExceptionAddress);
    void* frames[32]={};
    const USHORT count=CaptureStackBackTrace(0,32,frames,nullptr);
    for(USHORT i=0;i<count;++i) crash_address("frame",frames[i]);
    InterlockedExchange(&active,0);
    return EXCEPTION_CONTINUE_SEARCH;
}
void enable_crash_report() {
    const char* value=std::getenv("OPTIMIZEVDB_CI_BACKTRACE");
    if(value && std::string(value)=="1") {
        if(!AddVectoredExceptionHandler(1,report_exception))
            std::cerr<<"OVDB_EXCEPTION handler unavailable: "<<GetLastError()<<std::endl;
    }
}
#endif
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
               const fs::path& path,const std::string& actual,const char* name,int generation=0) {
    const auto oldPath=vol.GetFieldPath(TfToken(name));
    const auto fieldPath=vol.GetPath().AppendChild(TfToken(std::string(name)+"_"+std::to_string(generation)));
    auto field=UsdVolOpenVDBAsset::Define(stage,fieldPath);
    field.CreateFilePathAttr(VtValue(SdfAssetPath(utf8(fs::absolute(path)))));
    field.CreateFieldNameAttr(VtValue(TfToken(actual)));
    if(!vol.CreateFieldRelationship(TfToken(name),fieldPath))
        throw std::runtime_error("Unable to bind VDB field");
    // Rebind to a new field identity only on an asset/grid change. This also
    // dirties the dependent volume binding on legacy Hydra delegates.
    if(!oldPath.IsEmpty() && oldPath!=fieldPath) stage->RemovePrim(oldPath);
}
UsdStageRefPtr make_stage(const fs::path& source,const json& r) {
    trace_phase("create USD stage");
    auto stage=UsdStage::CreateInMemory();
    trace_phase("author USD schema and volume");
    UsdGeomSetStageUpAxis(stage,UsdGeomTokens->z);
    UsdGeomSetStageMetersPerUnit(stage,1.0);
    auto vol=UsdVolVolume::Define(stage,SdfPath("/Volume"));
    add_field(stage,vol,source,r.value("density_grid",std::string("density")),"density");
    const float blackbody=r.value("blackbody",0.f);
    if(blackbody>0)
        add_field(stage,vol,source,r.value("temperature_grid",std::string("temperature")),"temperature");
    trace_phase("author USD material");
    const auto material=UsdShadeMaterial::Define(stage,SdfPath("/Material"));
    auto shader=UsdShadeShader::Define(stage,SdfPath("/Material/VolumeShader"));
    shader.CreateIdAttr(VtValue(TfToken("cycles_principled_volume")));
    shader.CreateInput(TfToken("density_attribute"),SdfValueTypeNames->String).Set(std::string("density"));
    shader.CreateInput(TfToken("density"),SdfValueTypeNames->Float).Set(r.value("density",1.f));
    shader.CreateInput(TfToken("color"),SdfValueTypeNames->Color3f).Set(GfVec3f(.65f));
    shader.CreateInput(TfToken("color_attribute"),SdfValueTypeNames->String).Set(std::string());
    shader.CreateInput(TfToken("blackbody_intensity"),SdfValueTypeNames->Float).Set(blackbody);
    shader.CreateInput(TfToken("temperature_attribute"),SdfValueTypeNames->String).Set(std::string("temperature"));
    // Native Cycles terminal names use the socket's case-sensitive UI name.
    // HdCyclesMaterial::BuildShaderGraph passes the upstream output token to
    // ShaderNode::output(), which compares ShaderIO::name() == ui_name.
    // The USD material terminal remains "cycles:volume"; its source must be "Volume".
    auto output=shader.CreateOutput(TfToken("Volume"),SdfValueTypeNames->Token);
    if(!material.CreateVolumeOutput(TfToken("cycles")).ConnectToSource(output) ||
       !UsdShadeMaterialBindingAPI::Apply(vol.GetPrim()).Bind(material))
        throw std::runtime_error("Unable to bind volume material");
    trace_phase("author USD dome light");
    auto dome=UsdLuxDomeLight::Define(stage,SdfPath("/Dome"));
    dome.CreateIntensityAttr(VtValue(.25f));
    dome.CreateColorAttr(VtValue(GfVec3f(1.f)));
    return stage;
}
void write_frame(const fs::path& output,HdRenderBuffer& buffer,int width,int height,int percent=-1,
                 int generation=0,int fieldLoads=0,int resets=0) {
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
    if(generation>0) {
        const uint32_t header[]={uint32_t(generation),uint32_t(percent),uint32_t(fieldLoads),uint32_t(resets)};
        f.write(reinterpret_cast<const char*>(header),sizeof(header));
    } else if(percent>=0) {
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
void validate(const json& r) {
    const int w=r.at("width"),h=r.at("height"),samples=r.at("samples");
    if(w<1||h<1||w>2048||h>2048||samples<1||samples>4096)
        throw std::runtime_error("Invalid render budget");
}
GfCamera camera_value(const json& r) {
    const auto m=r.at("camera").get<std::vector<double>>();
    if(m.size()!=12||!std::all_of(m.begin(),m.end(),[](double x){return std::isfinite(x);}))
        throw std::runtime_error("Invalid camera");
    GfVec3d eye(m[3],m[7],m[11]),forward(m[2],m[6],m[10]),up(m[1],m[5],m[9]);
    const auto view=GfMatrix4d(1.0).SetLookAt(eye,eye+forward,up);
    GfCamera camera;
    camera.SetTransform(view.GetInverse());
    camera.SetPerspectiveFromAspectRatioAndFieldOfView(
        double(r.at("width").get<int>())/r.at("height").get<int>(),45.0,GfCamera::FOVVertical);
    return camera;
}
void update_scene(const UsdStageRefPtr& stage, const fs::path& source, const json& r,
                  const fs::path& oldSource,const json& old,int generation) {
    auto vol=UsdVolVolume::Get(stage,SdfPath("/Volume"));
    auto shader=UsdShadeShader::Get(stage,SdfPath("/Material/VolumeShader"));
    if(oldSource!=source || r.at("density_grid")!=old.at("density_grid"))
        add_field(stage,vol,source,r.at("density_grid").get<std::string>(),"density",generation);
    const bool temp=r.value("blackbody",0.f)>0, oldTemp=old.value("blackbody",0.f)>0;
    if(temp && (!oldTemp || oldSource!=source || r.at("temperature_grid")!=old.at("temperature_grid")))
        add_field(stage,vol,source,r.at("temperature_grid").get<std::string>(),"temperature",generation);
    if(!temp && oldTemp) {
        const auto path=vol.GetFieldPath(TfToken("temperature"));
        vol.BlockFieldRelationship(TfToken("temperature"));
        if(!path.IsEmpty()) stage->RemovePrim(path);
    }
    if(r.at("density")!=old.at("density"))
        shader.GetInput(TfToken("density")).Set(r.at("density").get<float>());
    if(r.at("blackbody")!=old.at("blackbody"))
        shader.GetInput(TfToken("blackbody_intensity")).Set(r.at("blackbody").get<float>());
    if(r.at("camera")!=old.at("camera") || r.at("width")!=old.at("width") || r.at("height")!=old.at("height"))
        UsdGeomCamera::Get(stage,SdfPath("/Camera")).SetFromCamera(camera_value(r),UsdTimeCode::Default());
}
int stat_int(const VtDictionary& stats,const char* key) {
    const auto it=stats.find(key);
    if(it==stats.end()||!it->second.IsHolding<int>())
        throw std::runtime_error(std::string("Missing render statistic: ")+key);
    return it->second.UncheckedGet<int>();
}
void configure_view(UsdImagingGLEngine& engine,const json& r) {
    const int w=r.at("width"),h=r.at("height");
    engine.SetFraming(CameraUtilFraming(GfRect2i(GfVec2i(0),w,h)));
    engine.SetRenderBufferSize(GfVec2i(w,h));
}
void render(const fs::path& initialSource,const fs::path& output,const json& initial,bool live=false) {
    auto source=initialSource;
    auto r=initial;
    validate(r);
    if(fs::exists(output)||fs::is_symlink(output)) throw std::runtime_error("Output exists");
    trace_phase("make stage");
    auto stage=make_stage(source,r);
    trace_phase("author camera");
    const auto cameraPath=SdfPath("/Camera");
    UsdGeomCamera::Define(stage,cameraPath).SetFromCamera(camera_value(r),UsdTimeCode::Default());
    const bool trace=trace_enabled();
    if(trace) {
        std::string usda;
        if(stage->GetRootLayer()->ExportToString(&usda))
            std::cerr<<"OVDB_USD_STAGE\n"<<usda<<std::endl;
    }
    trace_phase("initialize Hydra engine");
    UsdImagingGLEngine engine(engine_params());
    verify_engine(engine);
    trace_phase("configure Hydra engine");
    const auto requested=r.at("device").get<std::string>();
    const auto actual=engine.GetRendererSetting(TfToken("cycles:device"));
    if(!actual.IsHolding<TfToken>() || actual.UncheckedGet<TfToken>().GetString()!=requested)
        throw std::runtime_error("hdCycles backend selection failed: "+requested);
    setting(engine,"cycles:samples",VtValue(r.at("samples").get<int>()));
    setting(engine,"cycles:integrator:seed",VtValue(r.value("seed",12345)));
    setting(engine,"cycles:integrator:use_adaptive_sampling",VtValue(false));
    setting(engine,"cycles:integrator:use_denoise",VtValue(false));
    setting(engine,"cycles:integrator:max_volume_bounce",VtValue(4));
    setting(engine,"stageMetersPerUnit",VtValue(1.0));
    setting(engine,"stageUpAxis",VtValue(UsdGeomTokens->z));
    engine.SetCameraPath(cameraPath);
    configure_view(engine,r);
    if(!engine.SetRendererAov(HdAovTokens->color))
        throw std::runtime_error("No Hydra color AOV");
    UsdImagingGLRenderParams params;
    params.frame=UsdTimeCode::Default();
    params.colorCorrectionMode=TfToken("disabled");
    params.gammaCorrectColors=false;
    params.enableSceneMaterials=true;
    params.enableSceneLights=true;
    params.enableLighting=true;
    const auto mailbox=fs::path(output).concat(live?".live":".progress");
    const auto updates=fs::path(output).concat(".request");
    const auto stop=fs::path(output).concat(".stop");
    int generation=r.value("generation",1);
    if(generation<1) throw std::runtime_error("Invalid generation");
    setting(engine,"optimizevdb:generation",VtValue(generation));
    auto last=std::chrono::steady_clock::now();
    auto started=last;
    int snapshots=0;
    bool delivered=false;
    std::string lastStatus;
    bool firstRender=true;
    while(true) {
        if(live && fs::exists(stop)) break;
        if(live && fs::exists(updates)) {
            json next;
            {std::ifstream input(updates); input>>next;}
            fs::remove(updates);
            validate(next);
            const int nextGeneration=next.at("generation");
            if(nextGeneration<=generation || next.at("device")!=r.at("device") ||
               next.at("threads")!=r.at("threads"))
                throw std::runtime_error("Invalid live render update");
            const auto nextSource=fs::u8path(next.at("source").get<std::string>());
            update_scene(stage,nextSource,next,source,r,nextGeneration);
            if(next.at("width")!=r.at("width")||next.at("height")!=r.at("height"))
                configure_view(engine,next);
            if(next.at("samples")!=r.at("samples"))
                setting(engine,"cycles:samples",VtValue(next.at("samples").get<int>()));
            if(next.at("seed")!=r.at("seed"))
                setting(engine,"cycles:integrator:seed",VtValue(next.at("seed").get<int>()));
            // A generation is a transport/accumulation identity, not a new scene.
            generation=nextGeneration;
            setting(engine,"optimizevdb:generation",VtValue(generation));
            source=nextSource;
            r=std::move(next);
            delivered=false;
            started=std::chrono::steady_clock::now();
        }
        if(delivered) {
            std::this_thread::sleep_for(std::chrono::milliseconds(20));
            continue;
        }
        if(firstRender) {
            trace_phase("first Hydra render");
            firstRender=false;
        }
        engine.Render(stage->GetPseudoRoot(),params);
        auto stats=engine.GetRenderStats();
        auto err=stats.find("optimizevdb:error");
        if(err!=stats.end() && err->second.IsHolding<std::string>() &&
           !err->second.UncheckedGet<std::string>().empty())
            throw std::runtime_error(err->second.UncheckedGet<std::string>());
        const int outGen=stat_int(stats,"optimizevdb:output_generation");
        const int doneGen=stat_int(stats,"optimizevdb:converged_generation");
        const int loads=stat_int(stats,"optimizevdb:field_loads");
        const int resets=stat_int(stats,"optimizevdb:reset_count");
        if(trace) {
            const auto it=stats.find("renderProgressAnnotation");
            const std::string status=it==stats.end()?std::string():it->second.GetWithDefault<std::string>();
            if(status!=lastStatus) {
                std::cerr<<"OVDB_PROGRESS "<<status<<" generation="<<generation
                         <<" output_generation="<<outGen<<" field_loads="<<loads
                         <<" resets="<<resets<<std::endl;
                lastStatus=status;
            }
        }
        const int w=r.at("width"),h=r.at("height");
        auto* buffer=engine.GetAovRenderBuffer(HdAovTokens->color);
        // The render thread may finish an OLD tile after the camera changes.
        // Never publish it as part of the new A/B pair.
        const bool done=outGen==generation && doneGen==generation && engine.IsConverged();
        const auto now=std::chrono::steady_clock::now();
        if(buffer && outGen==generation && (done || now-last>=std::chrono::milliseconds(100))) {
            if(done && loads<1) throw std::runtime_error("No OpenVDB field loaded by hdCycles");
            if(done && !live) {
                write_frame(output,*buffer,w,h);
                reply({{"samples",r.at("samples")},{"width",w},{"height",h},{"device",requested},
                       {"renderer","hdCycles"},{"snapshots",snapshots},{"field_loads",loads}});
                return;
            }
            if(!fs::exists(mailbox)) {
                const auto it=stats.find("fractionDone");
                const double progress=it==stats.end()?0.0:it->second.GetWithDefault<double>(0.0);
                const int pct=done?100:std::clamp(int(progress*100),0,99);
                if(live) write_frame(mailbox,*buffer,w,h,pct,generation,loads,resets);
                else write_frame(mailbox,*buffer,w,h,pct);
                ++snapshots;
                last=now;
                if(done) delivered=true; // Retain stage, device and VDB after convergence.
            }
        }
        if(now-started>std::chrono::minutes(15)) throw std::runtime_error("Hydra render timed out");
        std::this_thread::sleep_for(std::chrono::milliseconds(30));
    }
}
template<typename Char> int run(int argc,Char** argv) {
    try {
        trace_phase("worker entry");
        openvdb::initialize();
        if(argc==2 && fs::path(argv[1])=="devices") reply(devices());
        else if(argc==4 && fs::path(argv[1])=="bounds")
            reply(bounds(fs::path(argv[2]),utf8(fs::path(argv[3]))));
        else if(argc==5 && (fs::path(argv[1])=="render" || fs::path(argv[1])=="serve")) {
            std::ifstream config{fs::path(argv[4])};
            if(!config) throw std::runtime_error("Cannot read render request");
            json r; config>>r; render(fs::path(argv[2]),fs::path(argv[3]),r,fs::path(argv[1])=="serve");
        } else throw std::runtime_error("Usage: devices | bounds VDB GRID | render VDB RGBA REQUEST.json");
        return 0;
    } catch(const std::exception& error) {
        std::cerr<<error.what()<<std::endl; return 1;
    }
}
}
#ifdef _WIN32
int wmain(int argc,wchar_t** argv){enable_crash_report(); return run(argc,argv);}
#else
int main(int argc,char** argv){return run(argc,argv);}
#endif
