#!/bin/bash
# build_shots.sh <folder of Uber Demo Tools' UDT_DLL> <out.exe> [qla_shots.cpp or qla_stats.cpp]: the Windows build, on Linux with mingw-w64
set -e
U=$(realpath "$1"); OUT=$(realpath -m "$2"); HERE=$(dirname "$(realpath "$0")"); SRC=${3:-qla_shots.cpp}; W=$(mktemp -d); mkdir "$W/inc"; cd "$W"
for h in Windows ShlObj Shlwapi DbgHelp Psapi Shellapi; do echo "#include <$(echo $h | tr A-Z a-z).h>" > inc/$h.h; done
CC="x86_64-w64-mingw32-g++ -O2 -w -Iinc -I$U/include -I$U/src -I$U/src/apps -ffile-prefix-map=$U/=udt/ -ffile-prefix-map=$HERE/="
for c in "$U"/src/*.cpp "$U"/src/windows/*.cpp; do [ -f "$c" ] || continue; case $(basename "$c") in linux_*) continue;; esac; $CC -c "$c" -o "$(basename "$c").o"; done
$CC "$HERE/$SRC" ./*.o -static -lshlwapi -ldbghelp -lole32 -lshell32 -lwinmm -s -Wl,--no-insert-timestamp -o "$OUT"
rm -rf "$W"
