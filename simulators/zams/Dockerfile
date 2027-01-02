# SPDX-License-Identifier: Apache-2.0
# v0.5 Zams container recipe (v0.84.0 All-Native source build + uniform gcc-14 OSDI).
# Reproducibly builds Zams from 40-char tag commit with -C target-cpu=native and builds
# ECL-2.0 bsim4_ecl.osdi (--march native) using gcc-14 from SHA-256-pinned sources.
FROM ubuntu:24.04@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates curl gcc-14 g++-14 libc6-dev pkg-config make python3 git binutils \
    && ln -sf /usr/bin/gcc-14 /usr/local/bin/gcc \
    && ln -sf /usr/bin/gcc-14 /usr/local/bin/cc \
    && ln -sf /usr/bin/g++-14 /usr/local/bin/g++ \
    && ln -sf /usr/bin/g++-14 /usr/local/bin/c++ \
    && rm -rf /var/lib/apt/lists/*
ENV CC=gcc-14 CXX=g++-14

ARG RUST_VERSION=1.101.0
ENV RUSTUP_HOME=/usr/local/rustup CARGO_HOME=/usr/local/cargo PATH=/usr/local/cargo/bin:$PATH
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --default-toolchain "${RUST_VERSION}" --profile minimal

ARG ZAMS_TAG=v0.84.0
ARG ZAMS_COMMIT=3b1ac039d6788c33293f99a156924a9328b50529
WORKDIR /build
RUN git init -q zams-src \
    && git -C zams-src -c fetch.fsckObjects=true fetch --depth=1 --no-tags https://github.com/ds54e/zams.git "${ZAMS_COMMIT}" \
    && git -C zams-src checkout -q FETCH_HEAD \
    && test "$(git -C zams-src rev-parse HEAD)" = "${ZAMS_COMMIT}" \
    && (cd zams-src && RUSTFLAGS="-C target-cpu=native" CARGO_BUILD_JOBS=4 CARGO_PROFILE_RELEASE_DEBUG=0 cargo build --release --locked -p zams-cli) \
    && install -m755 zams-src/target/release/zams /usr/local/bin/zams \
    && curl -fLsS --retry 3 https://downloads.sourceforge.net/project/ngspice/ng-spice-rework/47/ngspice-47.tar.gz -o ng.tgz \
    && echo "894e649651f1838a14095e5a5439e7d3aa63e87ede14d283173fda4fcdef675f  ng.tgz" | sha256sum --check --strict - \
    && mv zams-src/crates/zams-osdi/pdk /build/osdi_build \
    && mkdir -p /build/osdi_src/tarballs \
    && mv ng.tgz /build/osdi_src/tarballs/ngspice-47.tar.gz \
    && mv zams-src/crates/zams-osdi/tests/osdi_mock/osdi_0_4.h /build/osdi_src/osdi.h \
    && echo "74f4385c231b9e24d8cef825f23b6047675c3a660c47c53ef07cf3acfaf18a65  /build/osdi_build/prepare_bsim4_ecl.py" | sha256sum --check --strict - \
    && echo "90e5ea040d9210c0586a30fb2aa6d155d8f5fa83997ec8b2ae32eb9943a14c24  /build/osdi_build/bsim4_ecl.sha256" | sha256sum --check --strict - \
    && echo "0f3eeb9ef3c9f0bea9b3c59f34c632555e2367f6e28722e219d8c3f1d655a16f  /build/osdi_src/osdi.h" | sha256sum --check --strict - \
    && python3 /build/osdi_build/prepare_bsim4_ecl.py --march native /build/osdi_src /usr/local/lib/bsim4_ecl.osdi \
    && test -s /usr/local/lib/bsim4_ecl.osdi \
    && rm -rf /build/zams-src /build/osdi_build /build/osdi_src /usr/local/cargo/registry /usr/local/cargo/git
COPY run /usr/local/bin/osb-adapter-run
RUN chmod +x /usr/local/bin/osb-adapter-run && env -u ZAMS_TAG -u ZAMS_COMMIT zams --version && gcc --version | head -n1
ENV PDK_ROOT=/pdk PDK=sky130A
ENTRYPOINT ["/usr/local/bin/osb-adapter-run"]
