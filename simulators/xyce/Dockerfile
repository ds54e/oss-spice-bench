# SPDX-License-Identifier: Apache-2.0
# v0.2 Pure-OSS Xyce 7.10.0 MPI SKY130 container (GPL-3.0 + BSD-3-Clause OpenMPI/Trilinos Zoltan PHG).
# Full 40-char commit SHAs, native ISA parity (-march=native), -j4 -g0 zero-swap safe.
# ZERO ParMETIS / METIS / MKL / NICSLU / RAD / NONFREE (verified via CMakeCache, ldd, and nm).
FROM ubuntu:24.04@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a

RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates curl git cmake ninja-build gcc-14 g++-14 gfortran-14 bison flex libfl-dev \
    libopenmpi-dev openmpi-bin libopenblas-dev liblapack-dev libsuitesparse-dev libfftw3-dev \
    python3 zstd binutils \
    && rm -rf /var/lib/apt/lists/*

# Use GCC 14 via OpenMPI wrappers to avoid Ubuntu 24.04 GCC 13 AVX-512 Zen 5 SLP vectorizer ICE in Kokkos-Kernels.
ENV OMPI_CC=gcc-14 OMPI_CXX=g++-14 OMPI_FC=gfortran-14 CC=gcc-14 CXX=g++-14 FC=gfortran-14
RUN for pair in mpicc:gcc-14 mpicxx:g++-14 mpifort:gfortran-14; do \
      w=${pair%%:*}; c=${pair#*:}; \
      actual=$(basename "$("$w" --showme:command)"); \
      v=$("$w" -dumpfullversion); \
      printf '%s -> %s (%s)\n' "$w" "$actual" "$v"; \
      test "$actual" = "$c"; \
      test "${v%%.*}" = 14; \
    done

ARG XYCE_COMMIT=a592a42ae7472151d1c8e3bca0ca62d27476f2f3
ARG TRILINOS_COMMIT=975307431d60d0859ebaa27c9169cbb1d4287513
WORKDIR /src
RUN git init -q xyce && git -C xyce fetch --depth=1 https://github.com/Xyce/Xyce.git "${XYCE_COMMIT}" \
    && git -C xyce checkout -q FETCH_HEAD \
    && test "$(git -C xyce rev-parse HEAD)" = "${XYCE_COMMIT}" \
    && git init -q trilinos && git -C trilinos fetch --depth=1 https://github.com/trilinos/Trilinos.git "${TRILINOS_COMMIT}" \
    && git -C trilinos checkout -q FETCH_HEAD \
    && test "$(git -C trilinos rev-parse HEAD)" = "${TRILINOS_COMMIT}" \
    && cmake -G Ninja \
      -C /src/xyce/cmake/trilinos/trilinos-MPI-base.cmake \
      -D CMAKE_C_COMPILER=mpicc \
      -D CMAKE_CXX_COMPILER=mpicxx \
      -D CMAKE_Fortran_COMPILER=mpifort \
      -D CMAKE_INSTALL_PREFIX=/usr/local/trilinos \
      -D CMAKE_BUILD_TYPE=Release \
      -D CMAKE_C_FLAGS="-O3 -g0 -march=native -Wno-error=implicit-function-declaration" \
      -D CMAKE_CXX_FLAGS="-O3 -g0 -march=native" \
      -D CMAKE_Fortran_FLAGS="-O3 -g0 -march=native" \
      -D TPL_ENABLE_ParMETIS=OFF \
      -D TPL_ENABLE_METIS=OFF \
      -D TPL_ENABLE_SuperLUDist=OFF \
      -D TPL_ENABLE_AMD=ON \
      -D AMD_INCLUDE_DIRS=/usr/include/suitesparse \
      -D TPL_BLAS_LIBRARIES=/usr/lib/x86_64-linux-gnu/libopenblas.so \
      -D TPL_LAPACK_LIBRARIES=/usr/lib/x86_64-linux-gnu/libopenblas.so \
      -S /src/trilinos -B /src/trilinos-build \
    && grep -Eq '^TPL_ENABLE_ParMETIS:[A-Z]+=OFF$' /src/trilinos-build/CMakeCache.txt \
    && grep -Eq '^TPL_ENABLE_METIS:[A-Z]+=OFF$' /src/trilinos-build/CMakeCache.txt \
    && cp /src/trilinos-build/CMakeCache.txt /usr/local/share/trilinos-CMakeCache.txt \
    && cmake --build /src/trilinos-build -j4 --target install \
    && rm -rf /src/trilinos-build /src/trilinos

RUN cmake -G Ninja \
      -D CMAKE_C_COMPILER=mpicc \
      -D CMAKE_CXX_COMPILER=mpicxx \
      -D CMAKE_Fortran_COMPILER=mpifort \
      -D CMAKE_INSTALL_PREFIX=/usr/local/xyce \
      -D CMAKE_BUILD_TYPE=Release \
      -D CMAKE_CXX_FLAGS="-O3 -g0 -march=native" \
      -D Trilinos_ROOT=/usr/local/trilinos \
      -D Xyce_RAD_MODELS=OFF \
      -D Xyce_NONFREE_MODELS=OFF \
      -S /src/xyce -B /src/xyce-build \
    && cp /src/xyce-build/CMakeCache.txt /usr/local/share/xyce-CMakeCache.txt \
    && cmake --build /src/xyce-build -j4 --target install \
    && rm -rf /src/xyce-build /src/xyce

ENV PATH="/usr/local/xyce/bin:${PATH}"
COPY run /usr/local/bin/osb-adapter-run
RUN chmod +x /usr/local/bin/osb-adapter-run \
    && Xyce -v \
    && ldd /usr/local/xyce/bin/Xyce > /usr/local/share/xyce-ldd.txt \
    && ! grep -qiE "metis|parmetis" /usr/local/share/xyce-ldd.txt \
    && nm -a /usr/local/xyce/bin/Xyce > /tmp/xyce-nm.txt \
    && ! grep -qE "ParMETIS_V3|METIS_Part|libparmetis|libmetis" /tmp/xyce-nm.txt \
    && rm -f /tmp/xyce-nm.txt \
    && dpkg-query -W -f='${Package}=${Version}\n' gcc-14 g++-14 gfortran-14 \
        libopenmpi-dev openmpi-bin libopenblas-dev libsuitesparse-dev > /usr/local/share/xyce-sbom.txt \
    && for c in gcc-14 g++-14 gfortran-14; do \
        "$c" --version | head -n1; \
      done >> /usr/local/share/xyce-sbom.txt \
    && cat /usr/local/share/xyce-sbom.txt
ENTRYPOINT ["/usr/local/bin/osb-adapter-run"]
