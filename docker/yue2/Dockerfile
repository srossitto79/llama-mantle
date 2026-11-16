# yue2.cpp (YuE2 song generation) server image.
#
# Runs as a sibling container started by llama-swap, like the Strata entries:
# it is not a llama.cpp fork, so it does not belong in /backends or in the
# unified image (two extra CUDA compiles on every llama-swap rebuild).
#
# Build:
#   docker build -t yue2-cpp:cuda docker/yue2
#   docker build --build-arg YUE2_REF=<sha> --build-arg CUDA_ARCH=86 -t yue2-cpp:cuda docker/yue2

ARG CUDA_VERSION=12.9.1

FROM nvidia/cuda:${CUDA_VERSION}-devel-ubuntu24.04 AS build

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential cmake git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

ARG YUE2_REPO=https://github.com/ServeurpersoCom/yue2.cpp.git
ARG YUE2_REF=c10dc4fa41d3529f77301843722d5694ea8aff20
ARG CUDA_ARCH=86-real
ARG MAX_BUILD_JOBS=4

WORKDIR /src
RUN git init yue2.cpp && cd yue2.cpp \
    && git remote add origin "${YUE2_REPO}" \
    && git fetch --depth=1 origin "${YUE2_REF}" \
    && git checkout FETCH_HEAD \
    && git submodule update --init --recursive --depth=1

# Link against the driver stub: the build host has no GPU driver.
RUN cd yue2.cpp && cmake -B build \
      -DCMAKE_BUILD_TYPE=Release \
      -DGGML_CUDA=ON \
      -DGGML_NATIVE=OFF \
      "-DCMAKE_CUDA_ARCHITECTURES=${CUDA_ARCH}" \
      "-DCMAKE_EXE_LINKER_FLAGS=-Wl,-rpath-link,/usr/local/cuda/lib64/stubs -L/usr/local/cuda/lib64/stubs -lcuda" \
      "-DCMAKE_SHARED_LINKER_FLAGS=-Wl,-rpath-link,/usr/local/cuda/lib64/stubs -L/usr/local/cuda/lib64/stubs -lcuda" \
    && cmake --build build --config Release -j"${MAX_BUILD_JOBS}" \
       --target yue-server yue-synth yue-plan \
    && mkdir -p /install \
    && cp build/yue-server build/yue-synth build/yue-plan /install/ \
    && find build -maxdepth 1 -name '*.so*' -exec cp -a {} /install/ \; \
    && echo "yue2.cpp: ${YUE2_REF}" > /install/version.txt

# ── Runtime ───────────────────────────────────────────────────────────

FROM nvidia/cuda:${CUDA_VERSION}-runtime-ubuntu24.04

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# Binaries and ggml backend .so files share one directory:
# ggml_backend_load_all() looks next to the executable.
COPY --from=build /install/ /app/
ENV LD_LIBRARY_PATH="/app:${LD_LIBRARY_PATH}"
ENV PATH="/app:${PATH}"
WORKDIR /app

EXPOSE 8087
ENTRYPOINT ["yue-server"]
CMD ["--host", "0.0.0.0", "--port", "8087", \
     "--model", "/models/YuE2-3B-Q8_0.gguf", \
     "--vae", "/models/YuE2-Vae-F32.gguf"]
