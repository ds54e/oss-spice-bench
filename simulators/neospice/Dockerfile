# SPDX-License-Identifier: Apache-2.0
# v0.3 Pure-OSS neospice v0.3.0 container (MIT, C++20, uniform gcc-14 -march=native, -ffp-contract=off upstream)
FROM ubuntu:24.04@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a

RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates curl git cmake ninja-build gcc-14 g++-14 libopenblas-dev libsleef-dev pkg-config python3 \
    && ln -sf /usr/bin/gcc-14 /usr/local/bin/gcc \
    && ln -sf /usr/bin/gcc-14 /usr/local/bin/cc \
    && ln -sf /usr/bin/g++-14 /usr/local/bin/g++ \
    && ln -sf /usr/bin/g++-14 /usr/local/bin/c++ \
    && rm -rf /var/lib/apt/lists/*

ARG NEOSPICE_COMMIT=9b306f546d189b77a8a42e5bed6ea802ab422749
WORKDIR /src
RUN git init -q neospice \
    && git -C neospice -c fetch.fsckObjects=true fetch --depth=1 --no-tags https://github.com/razorback16/neospice.git "${NEOSPICE_COMMIT}" \
    && git -C neospice checkout -q FETCH_HEAD \
    && test "$(git -C neospice rev-parse HEAD)" = "${NEOSPICE_COMMIT}" \
    && cmake -S neospice -B build -G Ninja \
       -DCMAKE_BUILD_TYPE=Release \
       -DCMAKE_C_COMPILER=gcc-14 \
       -DCMAKE_CXX_COMPILER=g++-14 \
       -DCMAKE_C_FLAGS="-march=native -g0" \
       -DCMAKE_CXX_FLAGS="-march=native -g0" \
       -DNEOSPICE_BUILD_TESTS=OFF \
       -DNEOSPICE_BUILD_CLI=ON \
    && cmake --build build -j 4 \
    && install -m 0755 build/neospice /usr/local/bin/neospice \
    && rm -rf /src/neospice /src/build

COPY run /usr/local/bin/osb-adapter-run
RUN chmod +x /usr/local/bin/osb-adapter-run
ENV PDK_ROOT=/pdk PDK=sky130A
ENTRYPOINT ["/usr/local/bin/osb-adapter-run"]
