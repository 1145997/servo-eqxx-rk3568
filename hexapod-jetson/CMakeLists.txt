cmake_minimum_required(VERSION 3.20)
project(hexapod LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

include_directories(${PROJECT_SOURCE_DIR}/include)

# Bibliothèque principale
add_library(hexapod_lib
    src/vec3d.cpp
    src/serial_comm.cpp
    src/ik_solver.cpp
    src/gait_engine.cpp
    src/body_oscillation.cpp
    src/walk_engine.cpp
    src/walk_engine_transitions.cpp
    src/mode_manager.cpp
    src/tcp_server.cpp
    src/sensor_monitor.cpp
    src/command_parser.cpp
)
target_link_libraries(hexapod_lib pthread)

# Exécutable principal
add_executable(hexapod src/main.cpp)
target_link_libraries(hexapod hexapod_lib)

# Tests
enable_testing()

add_executable(test_vec3d tests/test_vec3d.cpp)
target_link_libraries(test_vec3d hexapod_lib)
add_test(NAME test_vec3d COMMAND test_vec3d)

add_executable(test_serial_comm tests/test_serial_comm.cpp)
target_link_libraries(test_serial_comm hexapod_lib)
add_test(NAME test_serial_comm COMMAND test_serial_comm)

add_executable(test_ik_solver tests/test_ik_solver.cpp)
target_link_libraries(test_ik_solver hexapod_lib)
add_test(NAME test_ik_solver COMMAND test_ik_solver)

add_executable(test_gait_engine tests/test_gait_engine.cpp)
target_link_libraries(test_gait_engine hexapod_lib)
add_test(NAME test_gait_engine COMMAND test_gait_engine)

add_executable(test_body_oscillation tests/test_body_oscillation.cpp)
target_link_libraries(test_body_oscillation hexapod_lib)
add_test(NAME test_body_oscillation COMMAND test_body_oscillation)

add_executable(test_body_transform tests/test_body_transform.cpp)
target_link_libraries(test_body_transform hexapod_lib)
add_test(NAME test_body_transform COMMAND test_body_transform)

add_executable(test_walk_engine tests/test_walk_engine.cpp)
target_link_libraries(test_walk_engine hexapod_lib)
add_test(NAME test_walk_engine COMMAND test_walk_engine)

add_executable(test_mode_manager tests/test_mode_manager.cpp)
target_link_libraries(test_mode_manager hexapod_lib)
add_test(NAME test_mode_manager COMMAND test_mode_manager)

add_executable(test_tcp_server tests/test_tcp_server.cpp)
target_link_libraries(test_tcp_server hexapod_lib)
add_test(NAME test_tcp_server COMMAND test_tcp_server)

add_executable(test_sensor_monitor tests/test_sensor_monitor.cpp)
target_link_libraries(test_sensor_monitor hexapod_lib)
add_test(NAME test_sensor_monitor COMMAND test_sensor_monitor)

add_executable(test_command_parser tests/test_command_parser.cpp)
target_link_libraries(test_command_parser hexapod_lib)
add_test(NAME test_command_parser COMMAND test_command_parser)

add_executable(test_failsafe tests/test_failsafe.cpp)
target_link_libraries(test_failsafe hexapod_lib)
add_test(NAME test_failsafe COMMAND test_failsafe)
