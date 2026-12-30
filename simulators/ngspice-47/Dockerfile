# SPDX-License-Identifier: Apache-2.0
# Frozen v1.x benchmark anchor: ngspice-47 (KLU + OpenMP).
# Build natively on target host with -j4 -g0 (zero-swap safe on c8a.2xlarge).
# Publish only this recipe; never distribute compiled binary images.
FROM ubuntu:24.04@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates curl gcc g++ make bison flex libreadline-dev libtool \
    autoconf automake libsuitesparse-dev python3 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build
RUN curl -fLsS --retry 3 https://downloads.sourceforge.net/project/ngspice/ng-spice-rework/47/ngspice-47.tar.gz -o ng.tgz \
    && echo "894e649651f1838a14095e5a5439e7d3aa63e87ede14d283173fda4fcdef675f  ng.tgz" | sha256sum --check --strict - \
    && tar xzf ng.tgz && cd ngspice-47 \
    && CFLAGS="-O3 -g0 -march=native" ./configure --enable-klu --enable-openmp --disable-debug --without-x \
    && grep -q '^#define NGSPICEBUILDDATE ' src/include/ngspice/config.h \
    && sed -i 's|^#define NGSPICEBUILDDATE .*|#define NGSPICEBUILDDATE "pinned"|' src/include/ngspice/config.h \
    && make -j4 && make install && ldconfig \
    && rm -rf /build/ngspice-47 /build/ng.tgz
COPY run /usr/local/bin/osb-adapter-run
RUN chmod +x /usr/local/bin/osb-adapter-run && ngspice -v
ENV PDK_ROOT=/pdk PDK=sky130A
ENTRYPOINT ["/usr/local/bin/osb-adapter-run"]
