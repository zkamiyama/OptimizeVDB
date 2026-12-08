#include "core.hpp"
#include <iostream>
#include <stdexcept>

namespace {
template<class CharT>
int run(int argc, CharT** argv) {
    try {
        openvdb::initialize();
        using ovdb::fs::path;
        nlohmann::json result;
        if (argc == 3 && path(argv[1]) == "inspect") {
            result = ovdb::inspect(path(argv[2]));
        } else if (argc == 4 && path(argv[1]) == "compare") {
            result = ovdb::compare(path(argv[2]), path(argv[3]));
        } else if (argc == 3 && path(argv[1]) == "fixture") {
            ovdb::fixture(path(argv[2]));
            result = {{"schema", 1}};
        } else if (argc >= 6 && path(argv[1]) == "rewrite") {
            std::vector<std::string> grids;
            for (int i=6;i<argc;++i) {
                auto name=path(argv[i]).u8string();
                grids.emplace_back(name.begin(),name.end());
            }
            result = ovdb::rewrite(path(argv[2]), path(argv[3]),
                                   path(argv[4]).string(), path(argv[5]).string(), grids);
        } else {
            throw std::runtime_error("Usage: optimizevdb-worker inspect INPUT | rewrite INPUT OUTPUT PRECISION COMPRESSION");
        }
        std::cout << result.dump(-1, ' ', false, nlohmann::json::error_handler_t::replace) << '\n';
        return 0;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
}
#ifdef _WIN32
int wmain(int argc, wchar_t** argv) { return run(argc, argv); }
#else
int main(int argc, char** argv) { return run(argc, argv); }
#endif
