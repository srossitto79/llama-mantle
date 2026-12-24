# Runtime for trellis-server (TRELLIS.2 picture-to-3D, https://github.com/pwilkin/trellis.cpp v0.8.1).
#
# The image holds only the system library the prebuilt binary needs. The binary and the weights
# live in two Docker volumes:
#   trellis2-bin     the v0.8.1 Linux CUDA release unpacked (trellis-server and its libraries),
#                    sha256 5257d222a7a4becb9a125aa80b24328f91da22987777d86b312bad4ab237edae
#   trellis2-models  the full-precision GGUF files
#
# Build:
#   docker build -t trellis-run:local docker/trellis

FROM ubuntu:24.04
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 curl \
    && rm -rf /var/lib/apt/lists/*
ENV LD_LIBRARY_PATH=/opt/trellis
