#include "core.hpp"
#include <openvdb/io/Stream.h>
#include <openvdb/io/Compression.h>
#include <cmath>
#include <fstream>
#include <stdexcept>
#include <set>

namespace ovdb {
namespace {
using json = nlohmann::json;

// Stream input accepts native filesystem paths, including UTF-16 on Windows.
// Use the seekable Archive write path (OpenVDB 13.0) to retain file grid offsets.
class SeekableArchive : public openvdb::io::Stream {
public:
    void save(std::ostream& stream, const Volume& volume) const {
        openvdb::io::Archive::write(stream, *volume.grids, true, *volume.metadata);
    }
};

std::string resolveCompression(const std::string& method) {
    using A = openvdb::io::Archive;
    if (method == "auto")
        return A::hasBloscCompression() ? "blosc" : (A::hasZLibCompression() ? "zip" : "none");
    if (method == "blosc" && A::hasBloscCompression()) return method;
    if (method == "zip" && A::hasZLibCompression()) return method;
    if (method == "none") return method;
    throw std::runtime_error("Unknown or unavailable compression: " + method);
}
bool validHalf(float v) {
    return std::isfinite(v) && std::abs(v) <= 65504.0f;
}
bool validHalf(const openvdb::Vec3s& v) {
    return validHalf(v[0]) && validHalf(v[1]) && validHalf(v[2]);
}
template<typename GridT>
void validateHalf(const GridT& grid) {
    if (!validHalf(grid.background()))
        throw std::runtime_error("Half precision: unsafe background in grid " + grid.getName());
    // Includes inactive stored values and tiles, not merely active voxels.
    for (auto it = grid.tree().cbeginValueAll(); it; ++it) {
        if (!validHalf(it.getValue()))
            throw std::runtime_error("Half precision: nonfinite/out-of-range value in grid " + grid.getName());
    }
}
json describe(const Volume& volume) {
    json grids = json::array();
    for (const auto& g : *volume.grids) {
        grids.push_back({
            {"name", g->getName()}, {"type", g->type()},
            {"active_voxels", g->activeVoxelCount()},
            {"save_float_as_half", g->saveFloatAsHalf()},
            {"half_eligible", g->isType<openvdb::FloatGrid>() || g->isType<openvdb::Vec3SGrid>()}
        });
    }
    return grids;
}
}
Volume load(const fs::path& path) {
    std::ifstream stream(path, std::ios::binary);
    if (!stream) throw std::runtime_error("Cannot open input");
    openvdb::io::Stream reader(stream, false);
    auto grids = reader.getGrids();
    auto metadata = reader.getMetadata();
    if (!grids || !metadata) throw std::runtime_error("Unable to read VDB");
    return {grids, metadata};
}
void write(const fs::path& path, const Volume& volume, const std::string& compression) {
    const auto method = resolveCompression(compression);
    if (fs::exists(path) || fs::is_symlink(path))
        throw std::runtime_error("Output exists");
    SeekableArchive writer;
    using namespace openvdb::io;
    uint32_t flags = COMPRESS_NONE;
    if (method == "zip") flags = COMPRESS_ZIP | COMPRESS_ACTIVE_MASK;
    if (method == "blosc") flags = COMPRESS_BLOSC | COMPRESS_ACTIVE_MASK;
    writer.setCompression(flags);
    // Avoid precision/instancing ambiguity when grids share a tree.
    writer.setInstancingEnabled(false);
    std::ofstream stream(path, std::ios::binary | std::ios::out);
    if (!stream) throw std::runtime_error("Cannot open output");
    try {
        writer.save(stream, volume);
        stream.flush();
        if (!stream) throw std::runtime_error("Output write failed");
        stream.close();
        if (!stream) throw std::runtime_error("Output close failed");
    } catch (...) {
        stream.close();
        std::error_code ec;
        fs::remove(path, ec);
        throw;
    }
}
nlohmann::json inspect(const fs::path& path) {
    auto volume = load(path);
    return {{"schema", 1}, {"bytes", fs::file_size(path)}, {"grids", describe(volume)}};
}
nlohmann::json rewrite(const fs::path& source, const fs::path& target,
                       const std::string& precision, const std::string& compression,
                       const std::vector<std::string>& half_grids) {
    if (!half_grids.empty() && precision != "half")
        throw std::runtime_error("Selected half grids require half precision mode");
    if (precision != "preserve" && precision != "half")
        throw std::runtime_error("Unknown precision");
    if (fs::exists(target) || fs::is_symlink(target))
        throw std::runtime_error("Output exists");
    auto method = resolveCompression(compression);
    auto before = fs::file_size(source);
    auto volume = load(source);
    if (precision == "half") {
        const std::set<std::string> selected(half_grids.begin(),half_grids.end());
        std::set<std::string> seen;
        for (auto& g : *volume.grids) {
            if (!selected.empty()) {
                if (!selected.count(g->getName())) continue;
                if (!seen.insert(g->getName()).second)
                    throw std::runtime_error("Ambiguous grid name: "+g->getName());
                if (!(g->isType<openvdb::FloatGrid>() || g->isType<openvdb::Vec3SGrid>()))
                    throw std::runtime_error("Grid not eligible for half: "+g->getName());
            }
            if (g->isType<openvdb::FloatGrid>()) {
                validateHalf(*openvdb::gridPtrCast<openvdb::FloatGrid>(g));
                g->setSaveFloatAsHalf(true);
            } else if (g->isType<openvdb::Vec3SGrid>()) {
                validateHalf(*openvdb::gridPtrCast<openvdb::Vec3SGrid>(g));
                g->setSaveFloatAsHalf(true);
            }
        }
        if (!selected.empty() && selected != seen)
            throw std::runtime_error("A requested half grid was not found");
    }
    write(target, volume, method);
    return {{"schema", 1}, {"input_bytes", before}, {"output_bytes", fs::file_size(target)},
            {"precision", precision}, {"compression", method}, {"grids", describe(volume)}};
}
}
