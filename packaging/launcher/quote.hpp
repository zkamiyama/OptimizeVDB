// Windows CreateProcess quoting (inverse of the CRT argv parser).
#pragma once
#include <string>

inline std::wstring quote_arg(const std::wstring& value) {
    std::wstring result = L"\"";
    size_t slashes = 0;
    for (wchar_t c : value) {
        if (c == L'\\') {
            ++slashes;
        } else {
            if (c == L'"') {
                result.append(slashes * 2 + 1, L'\\');
            } else {
                result.append(slashes, L'\\');
            }
            slashes = 0;
            result += c;
        }
    }
    result.append(slashes * 2, L'\\');
    result += L'"';
    return result;
}
