# Unified Docker Container

These scripts create a custom llama-swap container that contains:

- llama-server for LLMs, rerank and embedding model support
- sd-server (stable-diffusion.cpp) for image generation
- whisper.cpp for ASR
- Llama Studio's GGUF transformation, training, evaluation, and lifecycle tools

The default `BUILD_PROFILE=all` is the power-user Studio image. It includes supported
runtime, core, training, evaluation, and advanced tools. Examples, PoCs, desktop apps,
documentation generators, and deprecated wrappers are excluded from every profile.

Build and run an NVIDIA image:

```shell
./docker/build-image.sh --cuda

docker run --rm -it --gpus all \
  -p 127.0.0.1:9292:8080 \
  -v /path/to/models:/models \
  -v /path/to/config.yaml:/etc/llama-swap/config/config.yaml \
  llama-swap:unified-cuda
```

The image uses `/models` for models, datasets, outputs, backend builds, and the default
file-backed Studio database configured by `config.example.yaml`. Preserve that volume.

See [Getting started with Llama Studio](../docs/llama-studio-getting-started.md) for
first-run workflows, LAN safety, storage and recovery, and the release-testing checklist.

## Audio sibling images

Speech and music servers are not llama.cpp forks, so they are neither built into the
unified image nor placed in `/backends`. llama-swap starts them as sibling containers
through the Docker socket, like the Strata entries.

| Image | Build | Serves |
|---|---|---|
| `audiocpp:cuda13` | `docker build -t audiocpp:cuda13 docker/audiocpp` | [audio.cpp](https://github.com/0xShug0/audio.cpp): `/v1/audio/speech`, `/v1/audio/transcriptions` |
| `yue2-cpp:cuda` | `docker build -t yue2-cpp:cuda docker/yue2` | [yue2.cpp](https://github.com/ServeurpersoCom/yue2.cpp): song generation, reached through `/upstream/<model>/` |

- `docker/audiocpp/server.json` lists the audio.cpp models. A llama-swap entry selects one
  with `useModelName`, which must match a `models[].id` there. Rebuild the image after
  editing it.
- The audio.cpp base image is pinned by digest and the yue2.cpp source by commit. Bump
  `AUDIOCPP_IMAGE` or `YUE2_REF` to upgrade.
- `GET /v1/audio/voices` on audio.cpp does not list voices packed inside a GGUF. Pass
  Kokoro voice ids (`af_heart`, `if_sara`, ...) directly.
- Weights in GGUF from `audio-cpp/audio.cpp-gguf` and `Serveurperso/YuE2-GGUF` on
  Hugging Face. Several, YuE2 included, are licensed for non-commercial use only.
