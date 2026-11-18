# ARGONAUTS node ESP32 (esp32-01 / esp32-02, from the kid in NVS). See README.md.
cmake_minimum_required(VERSION 3.16)
set(EXTRA_COMPONENT_DIRS "${CMAKE_CURRENT_LIST_DIR}/../sign_packet/components")
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(argonauts_node)
