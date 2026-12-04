#include "core.hpp"
#include <openvdb/io/File.h>
#include <chrono>
#include <cmath>
#include <iostream>
#include <stdexcept>

namespace {
void require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}
template<typename GridT>
typename GridT::Ptr find(const ovdb::Volume& v, const std::string& name) {
    for (auto& g : *v.grids)
        if (g->getName() == name && g->isType<GridT>())
            return openvdb::gridPtrCast<GridT>(g);
    throw std::runtime_error("Missing grid " + name);
}
}
int main() {
    using namespace openvdb;
    namespace fs = ovdb::fs;
    openvdb::initialize();
    auto dir = fs::temp_directory_path() / ("optimizevdb-test-" +
        std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()));
    try {
        fs::create_directory(dir);
        auto input = dir / "input.vdb";
        auto lossless = dir / "lossless.vdb";
        auto half = dir / "half.vdb";
        auto density = FloatGrid::create(0.0f);
        density->setName("density");
        density->setGridClass(GRID_FOG_VOLUME);
        density->setTransform(math::Transform::createLinearTransform(0.25));
        density->insertMeta("tag", StringMetadata("keep"));
        density->tree().setValue(Coord(1,2,3), 0.123456f);
        density->tree().setValueOff(Coord(2,2,3), 0.234567f);
        auto velocity = Vec3SGrid::create(Vec3s(0.0f));
        velocity->setName("velocity");
        velocity->setVectorType(VEC_CONTRAVARIANT_RELATIVE);
        velocity->tree().setValue(Coord(1,2,3), Vec3s(1.23456f, -2.34567f, 3.45678f));
        auto ids = Int32Grid::create(0);
        ids->setName("id");
        ids->tree().setValue(Coord(1,2,3), 123456);
        auto grids = std::make_shared<GridPtrVec>();
        grids->push_back(density); grids->push_back(velocity); grids->push_back(ids);
        auto meta = std::make_shared<MetaMap>();
        meta->insertMeta("project", StringMetadata("synthetic"));
        ovdb::Volume v{grids, meta};
        ovdb::write(input, v, "none");
        auto bytes = fs::file_size(input);
        ovdb::rewrite(input, lossless, "preserve", "auto");
        ovdb::rewrite(input, half, "half", "auto");
        for (auto& file : {lossless, half}) {
            auto result = ovdb::load(file);
            auto d = find<FloatGrid>(result, "density");
            auto vel = find<Vec3SGrid>(result, "velocity");
            auto id = find<Int32Grid>(result, "id");
            require(result.grids->size() == 3, "grid count");
            require(result.metadata->metaValue<std::string>("project") == "synthetic", "file metadata");
            require(d->metaValue<std::string>("tag") == "keep", "grid metadata");
            require(d->getGridClass() == GRID_FOG_VOLUME, "grid class");
            require(d->voxelSize()[0] == 0.25, "transform");
            require(vel->getVectorType() == VEC_CONTRAVARIANT_RELATIVE, "vector type");
            require(d->activeVoxelCount() == 1, "active topology");
            require(!d->tree().isValueOn(Coord(2,2,3)), "inactive state");
            require(id->tree().getValue(Coord(1,2,3)) == 123456, "integer value");
            bool lossy = file == half;
            require(d->saveFloatAsHalf() == lossy, "float precision flag");
            require(vel->saveFloatAsHalf() == lossy, "vector precision flag");
            float eps = lossy ? 0.001f : 0.0f;
            require(std::abs(d->tree().getValue(Coord(1,2,3)) - 0.123456f) <= eps, "scalar value");
            require(std::abs(d->tree().getValue(Coord(2,2,3)) - 0.234567f) <= eps, "inactive value");
            require(std::abs(vel->tree().getValue(Coord(1,2,3))[0] - 1.23456f) <= eps, "vector value");
        }
        // Exercise file-level named random access, not just the stream reader.
        io::File randomAccess(lossless.string());
        randomAccess.open(false);
        require(bool(randomAccess.readGrid("density")), "named grid read");
        randomAccess.close();
        require(fs::file_size(input) == bytes, "input changed");
        bool rejected = false;
        try { ovdb::rewrite(input, lossless, "preserve", "auto"); }
        catch (...) { rejected = true; }
        require(rejected, "collision accepted");
        density->tree().setValue(Coord(5,5,5), 70000.f);
        auto bad = dir / "overflow.vdb";
        auto out = dir / "must-not-exist.vdb";
        ovdb::write(bad, v, "none");
        rejected = false;
        try { ovdb::rewrite(bad, out, "half", "auto"); } catch (...) { rejected = true; }
        require(rejected && !fs::exists(out), "half overflow not rejected");
        fs::remove_all(dir);
        std::cout << "Native roundtrip passed\n";
        return 0;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        fs::remove_all(dir);
        return 1;
    }
}
