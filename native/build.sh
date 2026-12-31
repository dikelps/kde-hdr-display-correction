#!/bin/sh
set -eu
cd "$(dirname "$0")"
mkdir -p build
for name in layer xdg color idle; do
    wayland-scanner client-header protocols/$name.xml build/$name.h
    wayland-scanner private-code protocols/$name.xml build/$name.c
done
if pkg-config --exists wayland-client; then
    flags=$(pkg-config --cflags --libs wayland-client)
elif [ -n "${CONDA_PREFIX:-}" ]; then
    flags="-I$CONDA_PREFIX/include -L$CONDA_PREFIX/lib -lwayland-client"
else
    flags="-lwayland-client"
fi
${CC:-cc} -std=gnu11 -O2 -Wall -Wextra -Wno-unused-parameter -Ibuild patch.c build/*.c $flags -lm -o build/patch
