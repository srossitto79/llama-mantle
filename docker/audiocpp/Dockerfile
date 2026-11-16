# audio.cpp server with eSpeak-ng.
#
# The upstream image ships without eSpeak-ng, which Kokoro (and other
# phonemizing TTS families) load at runtime: requests fail with
# "Could not load eSpeak-ng". This layer adds it and nothing else.
#
# Runs as a sibling container started by llama-swap, like the Strata entries.
#
# Build:
#   docker build -t audiocpp:cuda13 docker/audiocpp
# Upgrade: bump AUDIOCPP_IMAGE to a newer digest and rebuild.

ARG AUDIOCPP_IMAGE=ghcr.io/0xshug0/audio.cpp:full-cuda13@sha256:2157599aa0056de8644590cf5128867a6ccbef00fb4b5b46f7a81a08b921d631
FROM ${AUDIOCPP_IMAGE}

USER root
RUN apt-get update && apt-get install -y --no-install-recommends libespeak-ng1 \
    && rm -rf /var/lib/apt/lists/*
USER 1000

COPY server.json /config/server.json
