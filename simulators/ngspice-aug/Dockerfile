# SPDX-License-Identifier: Apache-2.0
# v0.5 ngspice-augmentation (s179, KLU + OpenMP + flatB/capbase/capflat), uniform gcc-14 -O3 -g0 -march=native.
# Publish only this recipe; never distribute compiled binary images.
FROM ubuntu:24.04@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates curl git gcc-14 g++-14 make bison flex libreadline-dev libtool \
    autoconf automake libsuitesparse-dev python3 \
    && ln -sf /usr/bin/gcc-14 /usr/local/bin/gcc \
    && ln -sf /usr/bin/gcc-14 /usr/local/bin/cc \
    && ln -sf /usr/bin/g++-14 /usr/local/bin/g++ \
    && ln -sf /usr/bin/g++-14 /usr/local/bin/c++ \
    && rm -rf /var/lib/apt/lists/*
ENV CC=gcc-14 CXX=g++-14
ARG NGSPICE_AUG_TAG=s179
ARG NGSPICE_AUG_COMMIT=4c3642cf5d7412b9893521d1c0646a5d83cbd107
WORKDIR /build
RUN git init -q ngspice-aug-src \
    && git -C ngspice-aug-src -c fetch.fsckObjects=true fetch --depth=1 --no-tags https://github.com/sawmacharles/ngspice_augmentation-src.git "${NGSPICE_AUG_COMMIT}" \
    && git -C ngspice-aug-src checkout -q FETCH_HEAD \
    && test "$(git -C ngspice-aug-src rev-parse HEAD)" = "${NGSPICE_AUG_COMMIT}" \
    && cd ngspice-aug-src \
    && ./autogen.sh \
    && CFLAGS="-O3 -g0 -march=native" ./configure --enable-klu --enable-openmp --disable-debug --without-x \
    && grep -q '^#define NGSPICEBUILDDATE ' src/include/ngspice/config.h \
    && sed -i 's|^#define NGSPICEBUILDDATE .*|#define NGSPICEBUILDDATE "pinned"|' src/include/ngspice/config.h \
    && make -j4 && make install && ldconfig \
    && rm -rf /build/ngspice-aug-src
COPY run /usr/local/bin/osb-adapter-run
RUN chmod +x /usr/local/bin/osb-adapter-run && ngspice -v && gcc --version | head -n1
ENV PDK_ROOT=/pdk PDK=sky130A
ENTRYPOINT ["/usr/local/bin/osb-adapter-run"]
