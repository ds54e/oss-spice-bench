# SPDX-License-Identifier: Apache-2.0
# v0.2/v0.3 Pure-OSS Ohmic container (MIT OR Apache-2.0, native Rust BSIM4 + native .hdl Verilog-A)
# Pinned Rust toolchain, 40-char commit SHA, native ISA parity (-C target-cpu=native), -j4 -g0.
FROM ubuntu:24.04@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a

RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates curl git gcc g++ libc6-dev pkg-config python3 \
    && rm -rf /var/lib/apt/lists/*

ARG RUST_VERSION=1.101.0
ENV RUSTUP_HOME=/usr/local/rustup CARGO_HOME=/usr/local/cargo PATH=/usr/local/cargo/bin:$PATH
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --default-toolchain "${RUST_VERSION}" --profile minimal

ARG OHMIC_COMMIT=223c9b795dad9fc349b01a802dd09e918dd5e2ad
WORKDIR /src
RUN git init -q ohmic && git -C ohmic fetch --depth=1 https://github.com/CyberdyneCorp/ohmic.git "${OHMIC_COMMIT}" \
    && git -C ohmic checkout -q FETCH_HEAD \
    && test "$(git -C ohmic rev-parse HEAD)" = "${OHMIC_COMMIT}" \
    && cd ohmic \
    && LOCK_FLAG=""; if [ -f Cargo.lock ]; then LOCK_FLAG="--locked"; fi \
    && RUSTFLAGS="-C target-cpu=native" CARGO_BUILD_JOBS=4 CARGO_PROFILE_RELEASE_DEBUG=0 cargo build --release ${LOCK_FLAG} --bin ohmic \
    && install -m 0755 target/release/ohmic /usr/local/bin/ohmic \
    && rm -rf /src/ohmic /usr/local/cargo/registry /usr/local/cargo/git

COPY run /usr/local/bin/osb-adapter-run
RUN chmod +x /usr/local/bin/osb-adapter-run && ohmic --version
ENTRYPOINT ["/usr/local/bin/osb-adapter-run"]
