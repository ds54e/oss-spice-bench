# SPDX-License-Identifier: Apache-2.0
# v0.2 Pure-OSS Xyce 7.10.0 MPI SKY130 container (GPL-3.0 + BSD-3-Clause OpenMPI/Trilinos Zoltan PHG).
# Zero-swap safe on c8a.2xlarge: -j4 -g0, ZERO ParMETIS / METIS / MKL / NICSLU / RAD / NONFREE.
FROM ubuntu:24.04@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a

RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates curl git cmake ninja-build gcc g++ gfortran bison flex libfl-dev \
    libopenmpi-dev openmpi-bin libopenblas-dev liblapack-dev libsuitesparse-dev libfftw3-dev \
    python3 zstd binutils \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src
RUN git clone --depth=1 --branch Release-7.10.0 https://github.com/Xyce/Xyce.git xyce \
    && git clone --depth=1 --branch trilinos-release-14-4-0 https://github.com/trilinos/Trilinos.git trilinos \
    && cmake -G Ninja \
      -C /src/xyce/cmake/trilinos/trilinos-MPI-base.cmake \
      -D CMAKE_C_COMPILER=mpicc \
      -D CMAKE_CXX_COMPILER=mpicxx \
      -D CMAKE_Fortran_COMPILER=mpifort \
      -D CMAKE_INSTALL_PREFIX=/usr/local/trilinos \
      -D CMAKE_BUILD_TYPE=Release \
      -D CMAKE_C_FLAGS="-O3 -g0 -Wno-error=implicit-function-declaration" \
      -D CMAKE_CXX_FLAGS="-O3 -g0" \
      -D CMAKE_Fortran_FLAGS="-O3 -g0" \
      -D TPL_ENABLE_ParMETIS=OFF \
      -D TPL_ENABLE_METIS=OFF \
      -D TPL_ENABLE_SuperLUDist=OFF \
      -D TPL_ENABLE_AMD=ON \
      -D AMD_INCLUDE_DIRS=/usr/include/suitesparse \
      -D TPL_BLAS_LIBRARIES=/usr/lib/x86_64-linux-gnu/libopenblas.so \
      -D TPL_LAPACK_LIBRARIES=/usr/lib/x86_64-linux-gnu/libopenblas.so \
      -S /src/trilinos -B /src/trilinos-build \
    && cmake --build /src/trilinos-build -j4 --target install \
    && rm -rf /src/trilinos-build /src/trilinos

RUN cmake -G Ninja \
      -D CMAKE_C_COMPILER=mpicc \
      -D CMAKE_CXX_COMPILER=mpicxx \
      -D CMAKE_Fortran_COMPILER=mpifort \
      -D CMAKE_INSTALL_PREFIX=/usr/local/xyce \
      -D CMAKE_BUILD_TYPE=Release \
      -D CMAKE_CXX_FLAGS="-O3 -g0" \
      -D Trilinos_ROOT=/usr/local/trilinos \
      -D Xyce_RAD_MODELS=OFF \
      -D Xyce_NONFREE_MODELS=OFF \
      -S /src/xyce -B /src/xyce-build \
    && cmake --build /src/xyce-build -j4 --target install \
    && rm -rf /src/xyce-build /src/xyce

ENV PATH="/usr/local/xyce/bin:${PATH}"
COPY run /usr/local/bin/osb-adapter-run
RUN chmod +x /usr/local/bin/osb-adapter-run \
    && Xyce -v \
    && (! ldd /usr/local/xyce/bin/Xyce | grep -qiE "metis|parmetis")
ENTRYPOINT ["/usr/local/bin/osb-adapter-run"]
