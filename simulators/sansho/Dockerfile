# SPDX-License-Identifier: Apache-2.0
# v0.2 Pure-OSS Sansho container (MIT OR Apache-2.0, clean-room Rust BSIM4 4.8.2)
# Zero-swap safe on c8a.2xlarge: CARGO_BUILD_JOBS=4, -g0 (debug=0).
FROM ubuntu:24.04@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a

RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates curl git gcc libc6-dev pkg-config python3 \
    && rm -rf /var/lib/apt/lists/*

ENV RUSTUP_HOME=/usr/local/rustup CARGO_HOME=/usr/local/cargo PATH=/usr/local/cargo/bin:$PATH
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --default-toolchain stable --profile minimal

ARG SANSHO_COMMIT=6a93cecef9ce58c2f6b47f8260b5bef57763fd32
WORKDIR /src
RUN git clone https://github.com/hayatree/sansho.git sansho \
    && cd sansho && git checkout "${SANSHO_COMMIT}" \
    && CARGO_BUILD_JOBS=4 CARGO_PROFILE_RELEASE_DEBUG=0 cargo build --release --bin sansho \
    && install -m 0755 target/release/sansho /usr/local/bin/sansho \
    && rm -rf /src/sansho /usr/local/cargo/registry /usr/local/cargo/git

COPY run /usr/local/bin/osb-adapter-run
RUN chmod +x /usr/local/bin/osb-adapter-run && sansho --version
ENTRYPOINT ["/usr/local/bin/osb-adapter-run"]
