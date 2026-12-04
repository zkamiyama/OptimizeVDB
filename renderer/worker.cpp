// Standalone Cycles adapter; no Blender process or Blender Python module.
#include "device/device.h"
#include "scene/attribute.h"
#include "scene/background.h"
#include "scene/camera.h"
#include "scene/film.h"
#include "scene/image.h"
#include "scene/image_vdb.h"
#include "scene/integrator.h"
#include "scene/light.h"
#include "scene/object.h"
#include "scene/pass.h"
#include "scene/scene.h"
#include "scene/shader.h"
#include "scene/shader_graph.h"
#include "scene/shader_nodes.h"
#include "scene/volume.h"
#include "session/buffers.h"
#include "session/output_driver.h"
#include "session/session.h"
#include "util/log.h"
#include "util/path.h"
#include "util/transform.h"
#include <openvdb/io/Stream.h>
#include <nlohmann/json.hpp>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <algorithm>
#include <cmath>
#include <cstdlib>
#include "util/system.h"

namespace fs = std::filesystem;
using json = nlohmann::json;
using namespace ccl;

namespace {
bool tracing() { return std::getenv("OPTIMIZEVDB_TRACE_RENDER") != nullptr; }
void stage(const char* name) {
    if (tracing()) std::cerr << "OVDB_STAGE " << name << std::endl;
}
void reply(json value) {
    value["schema"] = 1;
    std::cout << "OVDB_RESULT " << value.dump(-1,' ',false,json::error_handler_t::replace) << std::endl;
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
json devices() {
    json compiled=json::array(), detected=json::array();
    for(auto type:Device::available_types()) compiled.push_back(Device::string_from_type(type));
    for(auto& d:Device::available_devices()) detected.push_back({
        {"id",d.id},{"backend",Device::string_from_type(d.type)},{"name",d.description},
        {"driver_ok",d.meets_driver_requirement},{"display_device",d.display_device},
        {"nanovdb",d.has_nanovdb}});
    return {{"compiled",compiled},{"devices",detected}};
}
DeviceInfo select_device(const std::string& id) {
    for(const auto& d:Device::available_devices()) {
        if(d.id==id && d.meets_driver_requirement) return d;
    }
    throw std::runtime_error("Device not detected or driver outdated: "+id);
}
// Do not quantize the preview volume a second time, which could mask file errors.
class FullPrecisionLoader : public VDBImageLoader {
public:
    FullPrecisionLoader(openvdb::GridBase::ConstPtr grid,const ccl::string& name)
        : VDBImageLoader(grid,name,0.f) {
#ifdef WITH_NANOVDB
        precision=32;
#endif
    }
};
void attach_grid(Scene* scene,Volume* vol,AttributeStandard standard,
                 openvdb::FloatGrid::ConstPtr grid,const ccl::string& name) {
    auto* attr=vol->attributes.add(standard);
    if(!attr) throw std::runtime_error("Could not attach volume attribute");
    attr->data_voxel_for_write()=scene->image_manager->add_image(
        make_unique<FullPrecisionLoader>(grid,name),ImageParams());
}
class FloatOutput : public OutputDriver {
public:
    explicit FloatOutput(const fs::path& path):path_(path){}
    bool written=false;
    void write_render_tile(const Tile& tile) override {
        stage("output.tile");
        if(tile.size!=tile.full_size || tile.offset.x!=0 || tile.offset.y!=0) return;
        vector<float> pixels(size_t(tile.size.x)*tile.size.y*4);
        if(!tile.get_pass_pixels("combined",4,pixels.data())) return;
        std::ofstream f(path_,std::ios::binary|std::ios::trunc);
        // Cycles is bottom-up; wire format is top-down linear RGBA float32.
        for(int y=tile.size.y-1;y>=0;--y)
            f.write(reinterpret_cast<const char*>(pixels.data()+size_t(y)*tile.size.x*4),
                    std::streamsize(tile.size.x*4*sizeof(float)));
        f.close();
        written=bool(f);
    }
private:
    fs::path path_;
};
void render(const fs::path& source,const fs::path& output,const json& r) {
    const int width=r.at("width"), height=r.at("height"), total=r.at("samples");
    const int offset=r.at("offset"), length=r.at("length");
    if(width<1||height<1||width>2048||height>2048||total<1||total>4096||
       offset<0||length<1||offset+length>total) throw std::runtime_error("Invalid render budget");
    if(fs::exists(output)||fs::is_symlink(output)) throw std::runtime_error("Render output exists");
    SessionParams params;
    params.device=select_device(r.at("device").get<std::string>());
    params.denoise_device=params.device;
    params.background=true; params.headless=true; params.use_auto_tile=false;
    params.use_resolution_divider=false; params.samples=total;
    params.use_sample_subset=true; params.sample_subset_offset=offset;
    params.sample_subset_length=length; params.threads=r.value("threads",0);
    SceneParams scene_params; scene_params.background=true;
    stage("session.create");
    auto session=make_unique<Session>(params,scene_params);
    stage("session.created");
    if(tracing()) {
        auto* progress = &session->progress;
        progress->set_update_callback([progress, last=ccl::string()]() mutable {
            ccl::string status, substatus;
            progress->get_status(status, substatus);
            const ccl::string current = status + " | " + substatus;
            if(current != last) {
                std::cerr << "OVDB_PROGRESS " << current << std::endl;
                last = current;
            }
        });
    }
    if(session->progress.get_error()) throw std::runtime_error(session->progress.get_error_message());
    auto* scene=session->scene.get();
    stage("volume.create");
    auto* volume=scene->create_node<Volume>();
    volume->name="VDB";
    stage("volume.attach_density");
    attach_grid(scene,volume,ATTR_STD_VOLUME_DENSITY,
                read_grid(source,r.value("density_grid",std::string("density"))),"density");
    float blackbody=r.value("blackbody",0.f);
    if(blackbody>0) attach_grid(scene,volume,ATTR_STD_VOLUME_TEMPERATURE,
                read_grid(source,r.value("temperature_grid",std::string("temperature"))),"temperature");
    stage("volume.shader_graph");
    auto graph=make_unique<ShaderGraph>();
    auto* node=graph->create_node<PrincipledVolumeNode>();
    node->set_density_attribute(ustring("density"));
    node->set_density(r.value("density",1.f));
    node->set_color(make_float3(0.65f,0.65f,0.65f));
    node->set_color_attribute(ustring());
    node->set_blackbody_intensity(blackbody);
    node->set_temperature_attribute(ustring("temperature"));
    graph->connect(node->output("Volume"),graph->output()->input("Volume"));
    auto* shader=scene->create_node<Shader>();
    shader->name="Volume shader";
    shader->set_graph(std::move(graph)); shader->tag_update(scene);
    array<Node*> shaders(1); shaders[0]=shader; volume->set_used_shaders(shaders);
    stage("volume.object");
    auto* object=scene->create_node<Object>();
    object->set_geometry(volume); object->set_tfm(transform_identity());
    stage("background.shader_graph");
    // Follow cycles_xml.cpp: configure the scene-owned default shader rather
    // than adding a second explicit reference to it in Background::shader.
    // A uniform world needs no BackgroundLight object (Cycles disables MIS
    // for spatially constant backgrounds).
    auto* world=scene->default_background;
    if(!world || scene->background->get_shader(scene)!=world)
        throw std::runtime_error("Invalid initial Cycles default background");
    auto bg=make_unique<ShaderGraph>();
    auto* bg_node=bg->create_node<BackgroundNode>();
    bg_node->set_color(make_float3(0.25f,0.25f,0.25f));
    bg_node->set_strength(1.f);
    bg->connect(bg_node->output("Background"),bg->output()->input("Surface"));
    world->set_graph(std::move(bg));
    world->tag_update(scene);
    scene->background->set_transparent(false);
    scene->background->tag_update(scene);
    stage("camera.settings");
    auto m=r.at("camera").get<std::vector<float>>();
    if(m.size()!=12 || !std::all_of(m.begin(),m.end(),[](float x){return std::isfinite(x);}))
        throw std::runtime_error("Invalid camera transform");
    scene->camera->set_matrix(make_transform(m[0],m[1],m[2],m[3],
        m[4],m[5],m[6],m[7],m[8],m[9],m[10],m[11]));
    scene->camera->set_full_width(width); scene->camera->set_full_height(height);
    scene->camera->set_fov(r.value("fov",0.785398163f));
    scene->camera->compute_auto_viewplane();
    scene->integrator->set_seed(r.value("seed",12345));
    scene->integrator->set_use_adaptive_sampling(false);
    scene->integrator->set_use_denoise(false);
    scene->integrator->set_max_volume_bounce(4);
    scene->film->set_exposure(1.f);
    auto* pass=scene->create_node<Pass>();
    pass->set_name(ustring("combined")); pass->set_type(PASS_COMBINED);
    auto driver=make_unique<FloatOutput>(output); auto* observer=driver.get();
    session->set_output_driver(std::move(driver));
    BufferParams buffer;
    buffer.width=buffer.full_width=width; buffer.height=buffer.full_height=height;
    // Validate ownership, not only a non-null pointer. Do not dereference a
    // shader until we know it belongs to the current scene.
    auto* effective_world=scene->background->get_shader(scene);
    bool world_owned=false;
    for(const auto* candidate:scene->shaders)
        if(candidate==effective_world) world_owned=true;
    if(!effective_world || !world_owned || effective_world!=world ||
       !effective_world->graph || effective_world->reference_count()==0)
        throw std::runtime_error("Invalid world shader ownership before render");
    stage("session.reset");
    session->reset(params,buffer);
    stage("session.start");
    session->start();
    stage("session.wait");
    session->wait();
    stage("session.completed");
    if(session->progress.get_error()) throw std::runtime_error(session->progress.get_error_message());
    if(session->device->have_error()) throw std::runtime_error(session->device->error_message());
    if(session->progress.get_cancel() || !observer->written)
        throw std::runtime_error("Cycles did not complete a full frame");
    if(fs::file_size(output)!=uintmax_t(width)*height*4*sizeof(float))
        throw std::runtime_error("Incomplete render buffer");
    reply({{"samples",length},{"offset",offset},{"width",width},{"height",height},
           {"device",params.device.id}});
    stage("session.destroy");
    session.reset();
    stage("session.destroyed");
}
template<typename Char> int run(int argc,Char** argv) {
    try {
        log_init(nullptr); path_init(); system_max_open_files_ensure(); openvdb::initialize();
        if(tracing()) log_level_set(LOG_LEVEL_INFO);
        if(argc==2 && fs::path(argv[1])=="devices") reply(devices());
        else if(argc==4 && fs::path(argv[1])=="bounds")
            reply(bounds(fs::path(argv[2]),fs::path(argv[3]).string()));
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
