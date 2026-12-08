#include <string>
#include <stdexcept>
#include <span>
#include <vector>
#if !defined(_DLL) || defined(_DEBUG)
#error Expected release dynamic CRT
#endif
__declspec(dllexport) std::string ovdb_boundary(std::vector<int> values) {
    std::span<const int> view(values);
    if (view.empty()) throw std::runtime_error("empty");
    return std::to_string(view.front());
}
