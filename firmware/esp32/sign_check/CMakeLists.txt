# sign_check: the first ESP-IDF build of firmware/esp32/sign_packet (used unchanged) and
# the C <-> Python test vectors run on a real ESP32. See README.md.
cmake_minimum_required(VERSION 3.16)
set(EXTRA_COMPONENT_DIRS "${CMAKE_CURRENT_LIST_DIR}/../sign_packet/components")
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
project(argonauts_sign_check)
