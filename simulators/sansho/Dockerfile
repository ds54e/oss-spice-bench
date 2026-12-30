# SPDX-License-Identifier: Apache-2.0
# v0.2 Pure-OSS Sansho container (MIT OR Apache-2.0, clean-room Rust BSIM4 4.8.2)
# Pinned Rust toolchain, 40-char commit SHA, native ISA parity (-C target-cpu=native), -j4 -g0.
FROM ubuntu:24.04@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a

RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates curl git gcc libc6-dev pkg-config python3 \
    && rm -rf /var/lib/apt/lists/*

ARG RUST_VERSION=1.101.0
ENV RUSTUP_HOME=/usr/local/rustup CARGO_HOME=/usr/local/cargo PATH=/usr/local/cargo/bin:$PATH
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --default-toolchain "${RUST_VERSION}" --profile minimal

ARG SANSHO_COMMIT=6a93cecef9ce58c2f6b47f8260b5bef57763fd32
WORKDIR /src
RUN git init -q sansho && git -C sansho fetch --depth=1 https://github.com/hayatree/sansho.git "${SANSHO_COMMIT}" \
    && git -C sansho checkout -q FETCH_HEAD \
    && test "$(git -C sansho rev-parse HEAD)" = "${SANSHO_COMMIT}" \
    && cd sansho \
    && LOCK_FLAG=""; if [ -f Cargo.lock ]; then LOCK_FLAG="--locked"; fi \
    && RUSTFLAGS="-C target-cpu=native" CARGO_BUILD_JOBS=4 CARGO_PROFILE_RELEASE_DEBUG=0 cargo build --release ${LOCK_FLAG} --bin sansho \
    && install -m 0755 target/release/sansho /usr/local/bin/sansho \
    && rm -rf /src/sansho /usr/local/cargo/registry /usr/local/cargo/git

COPY run /usr/local/bin/osb-adapter-run
RUN chmod +x /usr/local/bin/osb-adapter-run && sansho --version
ENTRYPOINT ["/usr/local/bin/osb-adapter-run"]
