cmake_minimum_required(VERSION 3.20)
project(wallet-service LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
find_package(Drogon 1.9.11 EXACT CONFIG REQUIRED)
find_package(libpqxx 7.10.1 EXACT CONFIG REQUIRED)
find_package(Threads REQUIRED)
find_package(OpenSSL REQUIRED)

add_executable(wallet-service
    src/main.cpp
    src/http/health.cpp
    src/http/api.cpp
    src/application/services.cpp
    src/application/webhook.cpp
    src/persistence/db_probe.cpp)
set_target_properties(wallet-service PROPERTIES CXX_EXTENSIONS OFF)
target_include_directories(wallet-service PRIVATE src)
target_link_libraries(wallet-service PRIVATE OpenSSL::Crypto Drogon::Drogon libpqxx::pqxx Threads::Threads)

if(CMAKE_BUILD_TYPE STREQUAL "Sanitizers")
    target_compile_options(wallet-service PRIVATE
        -O1 -g1 -fno-omit-frame-pointer -fsanitize=address,undefined
        -fno-sanitize-recover=all -fno-pie)
    target_link_options(wallet-service PRIVATE -fsanitize=address,undefined -no-pie)
endif()
