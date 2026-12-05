cmake_minimum_required(VERSION 3.24)
# CMake 4.2+ normalizes mixed Windows separators before POST_EXCLUDE_REGEXES.
# System DLLs and their API-set contracts must not enter the private closure.
if(POLICY CMP0207)
  cmake_policy(SET CMP0207 NEW)
endif()
if(CMAKE_HOST_WIN32)
  set(CMAKE_GET_RUNTIME_DEPENDENCIES_PLATFORM windows+pe)
  set(CMAKE_GET_RUNTIME_DEPENDENCIES_TOOL dumpbin)
elseif(CMAKE_HOST_APPLE)
  set(CMAKE_GET_RUNTIME_DEPENDENCIES_PLATFORM macos+macho)
  set(CMAKE_GET_RUNTIME_DEPENDENCIES_TOOL otool)
else()
  set(CMAKE_GET_RUNTIME_DEPENDENCIES_PLATFORM linux+elf)
  set(CMAKE_GET_RUNTIME_DEPENDENCIES_TOOL objdump)
endif()
get_filename_component(worker_dir "${WORKER}" DIRECTORY)
file(GET_RUNTIME_DEPENDENCIES
  EXECUTABLES "${WORKER}"
  LIBRARIES ${LIBRARIES}
  DIRECTORIES "${worker_dir}" "${PREFIX}/lib" "${PREFIX}/bin" "${PREFIX}/Library/bin" "${PREFIX}" "${worker_dir}/hydra"
  RESOLVED_DEPENDENCIES_VAR resolved
  UNRESOLVED_DEPENDENCIES_VAR missing
  CONFLICTING_DEPENDENCIES_PREFIX conflicts
  PRE_EXCLUDE_REGEXES "^[aA][pP][iI]-[mM][sS]-[wW][iI][nN]-.*" "^[eE][xX][tT]-[mM][sS]-[wW][iI][nN]-.*"
  POST_EXCLUDE_REGEXES
    "^[A-Za-z]:/([Ww]indows)/.*"
    "^/System/Library/.*" "^/usr/lib/.*" "^/usr/lib64/.*"
    "^/lib/.*" "^/lib64/.*")
if(missing)
  message(FATAL_ERROR "Unresolved runtime libraries: ${missing}")
endif()
if(conflicts_FILENAMES)
  message(FATAL_ERROR "Conflicting runtime libraries: ${conflicts_FILENAMES}")
endif()
list(REMOVE_DUPLICATES resolved)
string(REPLACE ";" "\n" lines "${resolved}")
file(WRITE "${OUTPUT}" "${lines}\n")
