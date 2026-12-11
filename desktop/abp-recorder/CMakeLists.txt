cmake_minimum_required(VERSION 3.20)
project(abp-recorder VERSION 0.1 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_AUTOMOC ON)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE RelWithDebInfo)
endif()

find_package(Qt6 REQUIRED COMPONENTS Widgets DBus Network)
find_package(KPipeWire REQUIRED)
find_package(KF6GlobalAccel QUIET)

add_executable(abp-recorder
  src/main.cpp
  src/ringbuffer.h
  src/portalcapture.cpp src/portalcapture.h
  src/recorder.cpp src/recorder.h
  src/sender.cpp src/sender.h
  src/reportdialog.cpp src/reportdialog.h
  src/trayapp.cpp src/trayapp.h
)
target_compile_options(abp-recorder PRIVATE -Wall -Wextra)
target_link_libraries(abp-recorder PRIVATE Qt6::Widgets Qt6::DBus Qt6::Network K::KPipeWire)

if(KF6GlobalAccel_FOUND)
  target_link_libraries(abp-recorder PRIVATE KF6::GlobalAccel)
  target_compile_definitions(abp-recorder PRIVATE ABP_HAVE_GLOBALACCEL)
  message(STATUS "KF6GlobalAccel found: global shortcut enabled")
endif()

include(GNUInstallDirs)
install(TARGETS abp-recorder RUNTIME DESTINATION ${CMAKE_INSTALL_BINDIR})
install(FILES abp-recorder.desktop DESTINATION ${CMAKE_INSTALL_DATADIR}/applications)
