cmake_minimum_required(VERSION 3.21)

set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>" CACHE STRING "")

project(TSW_Combat VERSION 0.1.0 LANGUAGES CXX)

configure_file(cmake/Version.h.in "${CMAKE_CURRENT_BINARY_DIR}/include/Version.h" @ONLY)

add_subdirectory(CommonLibSSE)

add_custom_target(${PROJECT_NAME}_GitVersion
	COMMAND ${CMAKE_COMMAND} -DSRC=${CMAKE_CURRENT_SOURCE_DIR} -DOUT=${CMAKE_CURRENT_BINARY_DIR}/include/GitVersion.h
		-P ${CMAKE_CURRENT_SOURCE_DIR}/cmake/GitVersion.cmake
	BYPRODUCTS ${CMAKE_CURRENT_BINARY_DIR}/include/GitVersion.h
	VERBATIM)

add_library(STB_EldenCombat SHARED src-stb/main.cpp src-elden/BlockKey.cpp src-elden/EldenCombo.cpp src-elden/EldenControls.cpp)
target_compile_features(STB_EldenCombat PRIVATE cxx_std_23)
target_compile_definitions(STB_EldenCombat PRIVATE NOMINMAX TSW_STB_PORT)
target_include_directories(STB_EldenCombat PRIVATE "${CMAKE_CURRENT_BINARY_DIR}/include" src src-elden)
target_link_libraries(STB_EldenCombat PRIVATE CommonLibSSE::CommonLibSSE)
target_precompile_headers(STB_EldenCombat PRIVATE src/PCH.h)
target_compile_options(STB_EldenCombat PRIVATE /utf-8 /permissive- /W4 /Zi /external:anglebrackets /external:W0)
add_dependencies(STB_EldenCombat TSW_Combat_GitVersion)
