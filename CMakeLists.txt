cmake_minimum_required(VERSION 3.20)

project(FrequencyModifier LANGUAGES CXX)

# C++17 を使う（std::filesystem など新しめの機能を使えるようにするため）
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# MSVC でソースを UTF-8 として読む（日本語のコメントや文字列が文字化けしないように）
if(MSVC)
    add_compile_options(/utf-8)
endif()

# 実行ファイル FrequencyModifier.exe を FileLoader.cpp から作る
# .cpp を増やしたら、ここに並べて追加する
add_executable(FrequencyModifier
    FileLoader.cpp
)
