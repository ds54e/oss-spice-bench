# SPDX-License-Identifier: Apache-2.0
# Tier-2 Pure-OSS Sumac container (MPL-2.0, BSIM4 + VBIC 1.2)
# Zero-swap safe on c8a.2xlarge: CARGO_BUILD_JOBS=4, -g0.
FROM ubuntu:24.04@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a

RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates curl git gcc g++ libc6-dev pkg-config python3 \
    && rm -rf /var/lib/apt/lists/*

ENV RUSTUP_HOME=/usr/local/rustup CARGO_HOME=/usr/local/cargo PATH=/usr/local/cargo/bin:$PATH
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --default-toolchain stable --profile minimal

ARG SUMAC_COMMIT=b5d3f807a043
WORKDIR /src
RUN git clone https://github.com/analogjedi/sumac-sim.git sumac \
    && cd sumac && git checkout "${SUMAC_COMMIT}" \
    && CARGO_BUILD_JOBS=4 CARGO_PROFILE_RELEASE_DEBUG=0 cargo build --release --bin sumac \
    && install -m 0755 target/release/sumac /usr/local/bin/sumac \
    && rm -rf /src/sumac /usr/local/cargo/registry /usr/local/cargo/git

COPY run /usr/local/bin/osb-adapter-run
RUN chmod +x /usr/local/bin/osb-adapter-run && sumac --version
ENTRYPOINT ["/usr/local/bin/osb-adapter-run"]
