# SPDX-License-Identifier: Apache-2.0
# Tier-2 Pure-OSS Sumac container (MPL-2.0, BSIM4 + VBIC 1.2)
# Pinned Rust toolchain, 40-char commit SHA, native ISA parity (-C target-cpu=native), -j4 -g0.
FROM ubuntu:24.04@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a

RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates curl git gcc g++ libc6-dev pkg-config python3 \
    && rm -rf /var/lib/apt/lists/*

ARG RUST_VERSION=1.101.0
ENV RUSTUP_HOME=/usr/local/rustup CARGO_HOME=/usr/local/cargo PATH=/usr/local/cargo/bin:$PATH
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --default-toolchain "${RUST_VERSION}" --profile minimal

ARG SUMAC_COMMIT=b5d3f807a04381ac60233bf50fb32e9d9a0a5c22
WORKDIR /src
RUN git init -q sumac && git -C sumac fetch --depth=1 https://github.com/analogjedi/sumac-sim.git "${SUMAC_COMMIT}" \
    && git -C sumac checkout -q FETCH_HEAD \
    && test "$(git -C sumac rev-parse HEAD)" = "${SUMAC_COMMIT}" \
    && cd sumac \
    && LOCK_FLAG=""; if [ -f Cargo.lock ]; then LOCK_FLAG="--locked"; fi \
    && RUSTFLAGS="-C target-cpu=native" CARGO_BUILD_JOBS=4 CARGO_PROFILE_RELEASE_DEBUG=0 cargo build --release ${LOCK_FLAG} --bin sumac \
    && install -m 0755 target/release/sumac /usr/local/bin/sumac \
    && rm -rf /src/sumac /usr/local/cargo/registry /usr/local/cargo/git

COPY run /usr/local/bin/osb-adapter-run
RUN chmod +x /usr/local/bin/osb-adapter-run && sumac --version
ENTRYPOINT ["/usr/local/bin/osb-adapter-run"]
