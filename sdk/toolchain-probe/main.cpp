#include <windows.h>
#include <string>
#include <vector>
#include <stdexcept>
#include <filesystem>
__declspec(dllimport) std::string ovdb_boundary(std::vector<int>);
int main() {
    if (ovdb_boundary({42}) != "42") return 1;
    try { ovdb_boundary({}); return 2; }
    catch (const std::runtime_error&) {}
    if (!FindResourceW(nullptr, MAKEINTRESOURCEW(101), MAKEINTRESOURCEW(10))) return 3;
    return std::filesystem::path(L"probe").empty() ? 4 : 0;
}
