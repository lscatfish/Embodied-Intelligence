# 把设备程序 PTX 嵌成 C++ 头（#924；与 #914 P0 相同的转义链路，符号名参数化）
# 用法：cmake -DINPUT=<ptx> -DOUTPUT=<header> -DSYMBOL=<符号名> -P embed_ptx.cmake
file(READ "${INPUT}" PTX_TEXT)
string(REPLACE "\\" "\\\\" PTX_TEXT "${PTX_TEXT}")
string(REPLACE "\"" "\\\"" PTX_TEXT "${PTX_TEXT}")
string(REPLACE "\r" "" PTX_TEXT "${PTX_TEXT}")
string(REPLACE "\n" "\\n\"\n\"" PTX_TEXT "${PTX_TEXT}")
file(WRITE "${OUTPUT}" "#pragma once\nstatic constexpr const char ${SYMBOL}[] = \"${PTX_TEXT}\";\n")
