# SPDX-License-Identifier: Apache-2.0
# MUST build natively on target m8a.2xlarge, NEVER cross-build on a laptop.
# Publish only this recipe. Never distribute GPL binary images or vendor a PDK.
FROM ubuntu:24.04@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates curl gcc g++ make bison flex libreadline-dev libtool \
    autoconf automake libsuitesparse-dev python3 util-linux git zstd binutils \
    && rm -rf /var/lib/apt/lists/*
COPY --from=public.ecr.aws/aws-cli/aws-cli:2.24.22@sha256:5e997ad5c46bf820a2d9cfcf107df438d9e6d4a4b93fbc5730ee05f1a0eee925 /usr/local/aws-cli /usr/local/aws-cli
RUN ln -s /usr/local/aws-cli/v2/current/bin/aws /usr/local/bin/aws && aws --version
WORKDIR /build
RUN curl -fLsS --retry 3 https://downloads.sourceforge.net/project/ngspice/ng-spice-rework/47/ngspice-47.tar.gz -o ng.tgz \
    && echo "894e649651f1838a14095e5a5439e7d3aa63e87ede14d283173fda4fcdef675f  ng.tgz" | sha256sum --check --strict - \
    && tar xzf ng.tgz && cd ngspice-47 \
    && CFLAGS="-O3 -march=native" ./configure --enable-klu --enable-openmp --disable-debug --without-x \
    && grep -q '^#define NGSPICEBUILDDATE ' src/include/ngspice/config.h \
    && sed -i 's|^#define NGSPICEBUILDDATE .*|#define NGSPICEBUILDDATE "pinned"|' src/include/ngspice/config.h \
    && make -j8 && make install && ldconfig
RUN curl -fLsS --retry 3 https://github.com/ds54e/zams/releases/download/v0.61.0/zams-v0.61.0-linux-x86_64.tar.gz -o zams.tgz \
    && echo "0f04b95c5cb205af9e65a942e43b5d669e171cbc8ede048e9e420278f21540d5  zams.tgz" | sha256sum --check --strict - \
    && tar xzf zams.tgz zams && install -m755 zams /usr/local/bin/zams
# The builder also compiles sibling C sources and runs check_osdi_isa.py.
# Fetch the whole pdk directory at the same immutable revision as the three pins.
RUN rev=0b7cd7c9a42ade24102fe11ee4994f6f5bb2d0a6 \
    && git init -q zams-src \
    && git -C zams-src -c fetch.fsckObjects=true fetch --depth=1 --no-tags https://github.com/ds54e/zams.git "$rev" \
    && git -C zams-src checkout "$rev" -- crates/zams-osdi/pdk crates/zams-osdi/tests/osdi_mock/osdi_0_4.h \
    && mv zams-src/crates/zams-osdi/pdk /build/osdi_build \
    && mkdir -p /build/osdi_src/tarballs \
    && cp ng.tgz /build/osdi_src/tarballs/ngspice-47.tar.gz \
    && mv zams-src/crates/zams-osdi/tests/osdi_mock/osdi_0_4.h /build/osdi_src/osdi.h \
    && echo "18ea0f26a505bb37e5968bd29b4d2219f044a4f96b2924a81bcbb3f98f6b3b0f  /build/osdi_build/prepare_bsim4_ecl.py" | sha256sum --check --strict - \
    && echo "90e5ea040d9210c0586a30fb2aa6d155d8f5fa83997ec8b2ae32eb9943a14c24  /build/osdi_build/bsim4_ecl.sha256" | sha256sum --check --strict - \
    && echo "0f3eeb9ef3c9f0bea9b3c59f34c632555e2367f6e28722e219d8c3f1d655a16f  /build/osdi_src/osdi.h" | sha256sum --check --strict - \
    && python3 /build/osdi_build/prepare_bsim4_ecl.py /build/osdi_src /usr/local/lib/bsim4_ecl.osdi \
    && test -s /usr/local/lib/bsim4_ecl.osdi
COPY calib.c .
RUN gcc -O3 -march=native -o /usr/local/bin/calib calib.c -lm
WORKDIR /bench
COPY bench.py fetch.py verify.py manifest.json result.schema.json Dockerfile ./
ENV PDK_ROOT=/pdk PDK=sky130A
