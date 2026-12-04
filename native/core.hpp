#pragma once
#include <filesystem>
#include <string>
#include <vector>
#include <openvdb/openvdb.h>
#include <nlohmann/json.hpp>

namespace ovdb {
namespace fs = std::filesystem;
struct Volume {
    openvdb::GridPtrVecPtr grids;
    openvdb::MetaMap::Ptr metadata;
};
Volume load(const fs::path& path);
void write(const fs::path& path, const Volume& volume, const std::string& compression);
nlohmann::json inspect(const fs::path& path);
nlohmann::json compare(const fs::path& source, const fs::path& target);
void fixture(const fs::path& path);
nlohmann::json rewrite(const fs::path& source, const fs::path& target,
                       const std::string& precision, const std::string& compression,
                       const std::vector<std::string>& half_grids = {});
}
