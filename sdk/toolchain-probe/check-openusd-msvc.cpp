// The actual patched upstream header must classify clang-cl as MSVC.
#include "pxr/base/arch/defines.h"
#if !defined(__clang__) || !defined(_MSC_VER) || !defined(ARCH_OS_WINDOWS)
#error This probe requires actual Windows clang-cl
#endif
#if !defined(ARCH_COMPILER_MSVC) || defined(ARCH_COMPILER_CLANG)
#error OpenUSD did not choose its MSVC implementation
#endif
#if ARCH_COMPILER_MSVC_VERSION != _MSC_VER
#error Compiler ABI version changed
#endif
#ifdef ARCH_PREPROCESSOR_MSVC_TRADITIONAL
#error Clang must keep its real conforming preprocessor
#endif
int ovdb_openusd_msvc_profile() { return ARCH_COMPILER_MSVC_VERSION; }
