# Execute the real OpenUSD compiler profile selection and defaults.
cmake_minimum_required(VERSION 3.20)
if(NOT EXISTS "${OVDB_OPENUSD_SOURCE}/cmake/defaults/CXXDefaults.cmake")
  message(FATAL_ERROR "Missing pinned OpenUSD checkout")
endif()
list(PREPEND CMAKE_MODULE_PATH "${OVDB_OPENUSD_SOURCE}/cmake/defaults")

function(check_profile compiler msvc gnu)
  set(CMAKE_CXX_COMPILER_ID "${compiler}")
  set(CMAKE_CXX_COMPILER_VERSION "21.1.8")
  set(MSVC "${msvc}")
  set(WIN32 "${msvc}")
  set(CMAKE_COMPILER_IS_GNUCXX "${gnu}")
  set(CMAKE_GENERATOR "Ninja")
  set(CMAKE_BUILD_TYPE "Release")
  set(PXR_ENABLE_COMPILER_CACHE OFF)
  set(PXR_ENABLE_PYTHON_SUPPORT OFF)
  set(PXR_BUILD_USDVIEW OFF)
  set(Boost_VERSION 109200)
  set(_PXR_CXX_FLAGS "")
  set(_PXR_CXX_WARNING_FLAGS "")
  set(_PXR_CXX_DEFINITIONS "")
  include(CXXDefaults)
  if(msvc)
    if(NOT _PXR_CXX_FLAGS MATCHES "/W3" OR
       NOT _PXR_CXX_FLAGS MATCHES "/wd4244" OR
       _PXR_CXX_FLAGS MATCHES "-Wno-" OR
       _PXR_CXX_FLAGS MATCHES "/wd[a-zA-Z]" OR
       NOT "-DNOMINMAX" IN_LIST _PXR_CXX_DEFINITIONS OR
       NOT "-DBOOST_ALL_NO_LIB" IN_LIST _PXR_CXX_DEFINITIONS)
      message(FATAL_ERROR "Wrong MSVC profile for ${compiler}: ${_PXR_CXX_FLAGS}; ${_PXR_CXX_DEFINITIONS}")
    endif()
  else()
    if(NOT _PXR_CXX_FLAGS MATCHES "-Wno-deprecated" OR
       _PXR_CXX_FLAGS MATCHES "/wd" OR
       _PXR_CXX_FLAGS MATCHES "/W3")
      message(FATAL_ERROR "Wrong GNU/Clang profile for ${compiler}: ${_PXR_CXX_FLAGS}")
    endif()
  endif()
endfunction()
check_profile("MSVC" TRUE FALSE)
check_profile("Clang" TRUE FALSE)
check_profile("Clang" FALSE FALSE)
check_profile("GNU" FALSE TRUE)
check_profile("AppleClang" FALSE FALSE)
message(STATUS "OVDB_OPENUSD_MSVC_PROFILE_OK")
