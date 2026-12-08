#include <winsock2.h>
#include <windows.h>
#include <dbghelp.h>
#include <shlwapi.h>
#pragma comment(lib, "Shlwapi.lib")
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
    // Exercise real symbols in the mixed-case SDK libraries, not empty archives.
    WSADATA data{};
    if (WSAStartup(MAKEWORD(2, 2), &data) != 0) return 5;
    WSACleanup();
    (void)SymGetOptions();
    if (!PathIsRelativeW(L"probe")) return 6;
    return std::filesystem::path(L"probe").empty() ? 4 : 0;
}
