# SPDX-License-Identifier: Apache-2.0
# v0.3 Pure-OSS Ohmic container (MIT OR Apache-2.0, native Rust BSIM4 + native .hdl Verilog-A)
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

ARG OHMIC_COMMIT=b8fb2060ec611308b13ca13887d53b3f0661a1f5
WORKDIR /src
RUN git init -q ohmic && git -C ohmic fetch --depth=1 https://github.com/CyberdyneCorp/ohmic.git "${OHMIC_COMMIT}" \
    && git -C ohmic checkout -q FETCH_HEAD \
    && test "$(git -C ohmic rev-parse HEAD)" = "${OHMIC_COMMIT}" \
    && cd ohmic \
    && RUSTFLAGS="-C target-cpu=native" CARGO_BUILD_JOBS=4 CARGO_PROFILE_RELEASE_DEBUG=0 cargo build --release --locked --bin ohmic \
    && install -m 0755 target/release/ohmic /usr/local/bin/ohmic \
    && rm -rf /src/ohmic /usr/local/cargo/registry /usr/local/cargo/git

COPY run /usr/local/bin/osb-adapter-run
RUN chmod +x /usr/local/bin/osb-adapter-run && ohmic --version && gcc --version | head -n1
ENTRYPOINT ["/usr/local/bin/osb-adapter-run"]
