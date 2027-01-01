# SPDX-License-Identifier: Apache-2.0
# v0.4 Pure-OSS ElectronSim container (MIT, OpenVAF OSDI 0.4 IHP SG13G2 path)
# Uniform gcc-14 + pinned Rust 1.101.0, 40-char commit SHA, native ISA parity (-C target-cpu=native).
FROM ubuntu:24.04@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a

RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates curl git gcc-14 g++-14 libc6-dev pkg-config python3 \
    && ln -sf /usr/bin/gcc-14 /usr/local/bin/gcc \
    && ln -sf /usr/bin/gcc-14 /usr/local/bin/cc \
    && ln -sf /usr/bin/g++-14 /usr/local/bin/g++ \
    && ln -sf /usr/bin/g++-14 /usr/local/bin/c++ \
    && rm -rf /var/lib/apt/lists/*
ENV CC=gcc-14 CXX=g++-14

ARG RUST_VERSION=1.101.0
ENV RUSTUP_HOME=/usr/local/rustup CARGO_HOME=/usr/local/cargo PATH=/usr/local/cargo/bin:$PATH
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --default-toolchain "${RUST_VERSION}" --profile minimal

ARG ELECTRONSIM_COMMIT=87df90f889358084af9b02b61ed49f69e964e584
WORKDIR /src
RUN git init -q electronsim && git -C electronsim fetch --depth=1 https://github.com/su3co/electronsim.git "${ELECTRONSIM_COMMIT}" \
    && git -C electronsim checkout -q FETCH_HEAD \
    && test "$(git -C electronsim rev-parse HEAD)" = "${ELECTRONSIM_COMMIT}" \
    && cd electronsim \
    && RUSTFLAGS="-C target-cpu=native" CARGO_BUILD_JOBS=4 CARGO_PROFILE_RELEASE_DEBUG=0 cargo build --release --locked \
    && install -m 0755 target/release/electronsim /usr/local/bin/electronsim \
    && rm -rf /src/electronsim /usr/local/cargo/registry /usr/local/cargo/git

COPY run /usr/local/bin/osb-adapter-run
RUN chmod +x /usr/local/bin/osb-adapter-run && electronsim --version && gcc --version | head -n1
ENTRYPOINT ["/usr/local/bin/osb-adapter-run"]
