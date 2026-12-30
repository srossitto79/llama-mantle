# Strata on demand

Swift 1.5 Flash Next IQ3_S, 128K context, INT8 KV, CPU vision, GPU 0, from the
image `strata:0.2.44-cuda13` (see Updating below).
llama-swap starts `strata-swift-iq3s` when selected and stops it on unload or idle expiry.
Its OpenAI API stays on the Compose network; no host port is published.

## API key

The image never serves without a key. Put one in `.env` (gitignored) next to the
Compose file:

```bash
printf 'STRATA_API_KEY=%s\n' "$(openssl rand -hex 24)" > .env
```

Compose passes it to llama-swap. The model entry hands it to the container as
`API_KEY` through `env:` (so it is not part of the logged command) and sends it
upstream with `apiKey:`. `GET /health` answers without a key, so the health check
needs nothing extra. llama-swap refuses to load `config.yaml` while
`STRATA_API_KEY` is unset.

## First start and run config

The GGUF folder is mounted read-only at `/models`. The first start prepares the pack
and MTP layer in the `strata-data` volume; a volume from the older 0.1.x image is
migrated in place (nothing downloaded again). Later starts serve in about a minute.

Strata applies the model card's sampling when a request sets none (since 0.2.23), but its
reasoning-loop recovery is off by default. After the first start, seed
`reasoning_loop_recovery: "recover"` into the saved run config:

```bash
bash docker/strata/seed-run-config.sh [volume ...]   # default strata-data
```

Strata rewrites the run config when its settings change (for example `GPU`); run the
script again after that.

## Use

Merge `model.yaml` under `models:` in the live `config.yaml` (already done on this
installation). For another host, adjust the bind source and Compose network.

Select `swift-1.5-qwen3.8-flash-next-iq3s-strata-station-128k` in llama-swap or your
OpenAI client. Suffixes `:off`, `:low`, `:medium` and `:high` choose reasoning effort.

```bash
docker logs -f strata-swift-iq3s
docker exec -it strata-swift-iq3s strata monitor
curl http://localhost:9292/running
```

## Qwen4-35B-A3B

`qwen4.yaml` serves Unsloth's UD-Q4_K_XL (`unsloth/Qwen4-35B-A3B-GGUF`, revision e1bd2361 since 2026-12-30) on Strata 0.2.44's
`strata-q4-lite` engine, INT8 KV, MTP and pictures, in two entries: 128K context (about 230 tok/s decode on
the 3090) and 256K (about 205 tok/s at short context, 149 tok/s with 227K tokens in context). Both keep 32K of
KV in VRAM and use 23 GB of it. Each has its own volume (`strata-qwen4`, `strata-qwen4-256k`), since the pack
and run config follow the context; they share the model folder. Suffixes `:off`, `:low`, `:medium`, `:high`
and `:xhigh` choose reasoning effort; Strata itself maps `medium` to `high`, as Qwen4's template has no medium.

**Image.** Upstream's published image is used when there is one (see Updating). For a release without one,
`build-image.sh` builds `strata:<version>-cuda13` locally from the release's signed engine packages
(the main engine plus `q4_lite`, `glimmer` and `nemochonk`, fetched by `fetch-shape-engine.py` with upstream's
own checks) and upstream's `tools/docker/build.sh`. It builds the latest release unless given a tag; a local
build replaces an image of the same name. Run it in WSL from the repo root; packages stay in `~/strata-pkgs`.

```bash
bash docker/strata/build-image.sh
```

**Model folder.** It is mounted read-write: setup writes `trunk40.gguf` (24 GB), `expert-profile-40x256.bin`
and the MTP runtime `mtp-rt/` beside the shards. It also needs `mmproj-BF16.gguf` from the same revision
(setup will not download into a folder you name). The pack is in each entry's volume.

**MTP runtime.** In 0.2.26 setup refuses its own drafter steps in Docker (its tool check rejects the `-I`
argument) and the start fails with exit code 6. Build `mtp-rt/` once by hand with the same three tools,
inside the image with the model folder at `/models`, then start normally:

```bash
P=/opt/strata/terminal/python/bin/python3 T=/opt/strata/terminal/tools W=/models/mtp-bf16
$P -I -B $T/mtp_fetch.py fetch --out $W \
  --repo https://huggingface.co/Qwen/Qwen4-35B-A3B/resolve/849378c8db0d4537b7c6731738147378729d8920/
$P -I -B $T/mtp_pack.py --src $W --experts q8_0 --out $W/mtp-q8_0.gguf
$P -I -B $T/mtp_rt.py --gguf $W/mtp-q8_0.gguf --out /models/mtp-rt && rm -rf $W
```

The fetch is 1.7 GB. Do the first start by hand too (`docker run` with the entry's arguments, without
`--rm`): preparing the trunk view and pack takes several minutes, longer than llama-swap waits. A second
entry on the same folder reuses the trunk view and MTP runtime and is ready in about 80 s.

The packs of revision e1bd2361 are **not** patched (see below). Until 2026-12-30, on revision 85a51187,
both volumes held a patched pack: Unsloth's Q8_0 tensors replaced by the original BF16 (see "BF16 patch for
Unsloth UD packs" below). Patch again after setup prepares the pack again.

## BF16 patch for Unsloth UD packs

**Why.** Unsloth's UD quants store some small tensors as Q8_0 that Strata's engine needs in BF16. Setup
(`--compat-bf16`) widens the Q8_0 values to BF16, so the pack carries their quantization error;
`conversions.json` in the pack lists them as lossy. Checked on 2026-12-05: the widened tensors are byte for
byte the GGUF's Q8_0 values, so setup downloads no BF16 originals.

| Pack | Tensors widened from Q8_0 | Patch |
|---|---|---|
| Qwen4-35B-A3B UD-Q4_K_XL (`strata-qwen4`, `strata-qwen4-256k`) | 302: `hc_*` and `output_hc_*` hyper-connections, `ssm_alpha`, `ssm_beta` | no since revision e1bd2361 |
| Qwen3.8 Flash Next UD-Q4_K_XL (`strata-data`, pack `unsloth-ud-q4_k_xl`) | 195: `hc_*_down/up`, `output_hc_*`, `ple_value` | yes |
| Swift 1.5 IQ3_S (`strata-data`, pack `swift-iq3_s`) | none: GSQ-RCO GGUFs carry them in BF16 | no |

**Source.** `bf16-patch.py` takes the originals from the `BF16/` GGUF Unsloth publishes in the same repo, at
the same revision as the quant (the revision Strata pins). It fetches only those tensors' byte ranges, 660
MiB for Qwen4 instead of 112 GB, and writes them over the widened copies in `dense.bin`, at the same offsets.
Before writing, it checks every tensor:

- the quant in the model folder still has the bytes the pack was built from (`conversions.json`'s sha256);
- every Q8_0 block scale of the quant equals `fp16(amax / 127)` of the BF16 block. A scale depends on the
  exact largest value in its block, so only the tensor Unsloth quantized matches all of them;
- the BF16 tensor is within Q8_0 rounding of the pack's copy (2% of its range).

Unsloth's BF16 GGUF and Qwen's safetensors give the same patched Qwen4 pack (sha256 below).

**Qwen4 revision e1bd2361 (2026-12-30).** `patch` refuses it: only 81 of the 302 tensors pass the scale proof,
and 12 (`hc_*` of a few layers, blocks 8 and 11 among them) differ from the BF16 GGUF by up to 25% of their
range. The quant no longer holds rounded copies of those originals, so writing them back would undo part of it.
The pack is served as setup widens it.

**When.** For every pack above that needs it (all patched since 2026-12-05), after every step that writes a
new pack, with the entry stopped:

- the first start of a new entry or volume;
- a Strata update, or a change of context or GPU, that makes setup prepare the pack again
  (`dense.bin` changes; the tool sees that and takes a fresh backup).

Run it in WSL from the repo root, once per volume:

```bash
patch_pack() {  # volume, model folder, pack name
  docker run --rm -v "$1":/data -v "$2":/models -v "$PWD/docker/strata:/tool:ro" --entrypoint bash \
    strata:0.2.44-cuda13 -c "P='/opt/strata/terminal/python/bin/python3 -I /tool/bf16-patch.py \
      --pack /data/Strata-data/packs/$3'; \$P fetch && \$P patch --write"
}
patch_pack strata-data /home/sross/gguf_models/unsloth_Qwen3.8-Flash-Next-GGUF-UD-Q4_K_XL unsloth-ud-q4_k_xl
```

- `fetch` keeps the tensors in `bf16-originals/` in the model folder (mounted read-write for this) and skips
  the ones already there.
- `patch` without `--write` only checks.
- The patched pack keeps the original as `dense.bin.q8bf16` and records the patch in
  `bf16-originals.json`. `restore` puts the original back.
- A new model needs its pack name, repo and revision in `SOURCES`, and any tensor the GGUF fuses in `FUSED`.

Patched `dense.bin` sha256 on 0.2.26: Qwen4 `16c548bb…dddb0e` (original `4b32dbce…893f`), Qwen3.8
`e258c0bb…68f1`.

**`STRATA_HC_Q8`.** On CUDA, with a GGUF that stores the hyper-connections as Q8_0 (the UD files), Strata
reads them from a 0.34 GiB (Qwen4) or 0.63 GiB (Qwen3.8) Q8_0 copy in the verify step of decode; the engine
log prints `STRATA_HC_Q8=1: ... Q8_0 hyper-connection projections for the verify read`. With that default,
decode uses Q8_0 hyper-connections even in a patched pack. `"env": {"STRATA_HC_Q8": "0"}` in the run config
turns it off, so decode reads the BF16 ones from the pack; the log line disappears.

**Measured on Qwen4, 2026-12-05.** Same tokens, teacher-forced, on the patched pack:

| | Original pack | Patched, `STRATA_HC_Q8=1` | Patched, `STRATA_HC_Q8=0` |
|---|---|---|---|
| top-1, 1K prompt + 15K | 88.15% | 88.17%, 88.23% | 88.24%, 88.16% |
| top-1, 8K prompt + 8K | 91.08% | 90.88% | 90.91% |
| decode, same session | | 230.6 tok/s | 216.1, 214.8 tok/s |

Two identical runs differ by up to 12 tokens of 15K, as much as any variant differs from another: neither the
patch nor `STRATA_HC_Q8=0` changes quality measurably, and `=0` decodes about 7% slower. The 7-item MMI probe
cannot tell them apart (two runs of the unchanged entry scored 103 and 48). Keep the default.

## DeepSeek V4.1 Flash

Removed from this installation (files, volumes and entries); kept here as the record of how it was set up.

`deepseek.yaml` holds five entries (16K, 32K, 64K, 128K, 256K) for the IST-DAS 2.00 bpw set:
138 GB of shards, the 111 GB Engram n-gram table and the 8 GB DSpark drafter, 257 GB
in total. On a 3090 with 110 GB of RAM, about 20 GB of experts stay on the card and
the rest are computed on the CPU from RAM.

- `~/gguf_models/strata-deepseek-v4.1-flash` is mounted as Strata's models folder.
  Setup downloads into it and checks every file against its pinned SHA-256. The
  Engram is read from disk for every token, so keep the folder off `/mnt/c` and `/mnt/f`.
- Each entry has its own volume (`strata-deepseek-<ctx>`) for its pack, run config and
  DeepSeek engine package (`/data/install/engine-dsv41`, about 660 MB).
- `seed-run-config.sh` does not apply: with no `sampling` block, 0.2.7 uses DeepSeek's
  model-card sampling, and the loop recovery swaps Qwen's effort sentence.

Download once, without loading the model, then prepare each context volume the same
way (it finds the files already there and only checks and packs). The two
`STRATA_*INSTALL*` settings are what `strata launch` passes; without them setup writes
the run config and engine into the container filesystem.

```bash
docker run --rm --gpus all \
  -v strata-deepseek-16k:/data \
  -v ~/gguf_models/strata-deepseek-v4.1-flash:/data/Strata-data/models \
  -w /opt/strata/terminal -e PYTHONPATH=/opt/strata/terminal \
  -e STRATA_CONTROL_INSTALL=1 -e STRATA_INSTALL_DIR=/data/install \
  --entrypoint /opt/strata/terminal/python/bin/python3 \
  ghcr.io/niko1221/strata:0.2.9-cuda13 \
  setup.py --yes --no-start --family deepseek41 --model IST-DAS-2.00bpw \
  --data-dir /data/Strata-data --context 16384 --vision yes --gpu 0
```

`--gpu 0` matches the entries' `GPU=0`; a different card makes the start drop the run
config and prepare it again. Copying `/data/install/engine-dsv41` from a prepared
volume first skips the engine download.

Merge the entries into `config.yaml` only once the download has finished: an entry
started earlier runs the same setup into the same folder. Suffixes `:off`, `:low`,
`:medium`, `:high` and `:max` choose reasoning effort (the template's default is high).

## Groot 280B A16B (removed)

Removed on 2026-11-15; the entry and run configs (`groot-280b-{64k,128k}-run-config.json`) stay as the record.

`groot-280b.yaml` serves GrootTeam's UD-Q4_K_XL (`GrootTeam/Groot-280B-A16B-261023-GGUF`: nine
shards, 356 GB, with `dspark-*-BF16.gguf` and `mmproj-*-BF16.gguf` in the folder above them), a
192-expert prune of DeepSeek V4.1 Flash on the same engine. Experts are MXFP4 (144 GB) and the
Engram table MXFP8 (203 GB). Setup pins DeepSeek's own files, so the `strata-groot280` volume
holds a hand-made pack and run configs, started with `strata serve --profile`:

- engine: `setup.get_dsv41_engine` run with `STRATA_CONTROL_INSTALL=1 STRATA_INSTALL_DIR=/data/install`
  (0.1.59 in `/data/install/engine-dsv41`);
- pack: `tools/dsv41/pack_gguf.py --model /models/UD-Q4_K_XL --dspark-gguf /models/dspark-...gguf
  --mmproj /models/mmproj-...gguf --out /data/packs/groot-280b`, checked with `strata-dsv41 --pack-info`;
- run configs: `/data/install/strata-groot-280b-{64k,128k}.json`, args `--pack ... --max-context N
  --eos 1 --vision on --dspark auto --reserve-mib 2048`.

Decode on the 3090 with 128 GB of RAM: 6 tok/s on the first request, 13.7 tok/s warm. With a 1024 MiB
reserve (1 GB of VRAM left free) a 22K-token answer at 128K hit the CUDA "unknown error" DeepSeek had
(`moe_down`, then every request failing); the reserve is 2048 since.

## Hy4-Flash SQ-96

Removed 2026-11-30 after a partial qwen-hard run, stopped before it finished; it did not perform well.
Files, volume and entry are gone. It came from `strata-engine/Hy4-Flash-Strata` on Hugging Face and
needs an image of 0.2.2x or newer.

## Updating

Every live entry (Flash-Next UD-Q4_K_XL, Qwen4, Muse Glimmer, NemoChonk) uses the same image,
`strata:0.2.44-cuda13` (upstream's `ghcr.io/niko1221/strata:0.2.44-cuda13`, retagged); keep only that one and move all entries together. For a new release, build it
with `build-image.sh` (or `docker pull` upstream's image once it bundles every engine the entries
need), change the tag in each entry, `model.yaml`, `qwen4.yaml` and `seed-run-config.sh`, then remove the
old image. The engines are inside the image: `strata update` in a container does not update them. The
volumes keep the pack, preset and run config. A new engine can make an old tuning result less useful:
start each entry once by hand with `-e TUNE=quick -e RETUNE=1`, then run `seed-run-config.sh` again if
the run config was rewritten. If setup prepared a pack again, patch it (see "BF16 patch for Unsloth UD
packs"). See upstream `docs/DOCKER.md` for every setting.

## Swift 1.5 Flash Next Heretic V2 IQ4_XS-plus

Removed from this installation after qwen-hard (88 items, temperature 0): 68.3% at medium and 70.8% at xhigh,
against 75.3% and 78.5% for Swift IQ3_XXS, with repetition-loop aborts IQ3_XXS did not have. Kept here as the
record of how it was set up. Its n-gram table is alone in shard 2, so `--ple-gguf` names that shard.

`swift-heretic.yaml` serves jackjusko's IQ4_XS-plus build
(`jackjusko/Swift-1.5-Flash-Next-Heretic-ReverseEngineer`, folder `IQ4_XS/`: six shards,
94.7 GB, and `strata-pack-heretic-v2-iq4_xs-plus.zip`). Setup pins Swift's files by SHA-256,
so the entry runs `strata serve` on a run config in its own volume, `strata-swift-heretic`:

- `/data/Strata-data/packs/heretic-v2-iq4xs-plus`: the repo's pre-built pack, unzipped. It
  names the shards and their offsets, so the shards must stay exactly as downloaded.
- `/data/Strata-data/mtp` and `models/mmproj-Swift-Qwen3.8-Flash-Next-BF16.gguf`: copied
  from `strata-data` (Swift's MTP layer and picture reader).
- `/data/install/strata-swift-heretic-iq4_xs-plus.json`: `swift-heretic-run-config.json`.

```bash
docker run --rm -v strata-data:/src:ro -v strata-swift-heretic:/dst \
  -v ~/gguf_models/jackjusko_Swift-1.5-Flash-Next-Heretic-V2-IQ4_XS-plus:/m:ro \
  -v "$PWD/docker/strata:/r:ro" --entrypoint bash ghcr.io/niko1221/strata:0.2.9-cuda13 -c '
    mkdir -p /dst/Strata-data/models /dst/Strata-data/packs /dst/install
    cp -a /src/Strata-data/mtp /dst/Strata-data/
    cp -a /src/Strata-data/models/mmproj-Swift-Qwen3.8-Flash-Next-BF16.gguf /dst/Strata-data/models/
    cd /dst/Strata-data/packs && /opt/strata/terminal/python/bin/python3 -I -c \
      "import zipfile; zipfile.ZipFile(\"/m/strata-pack-heretic-v2-iq4_xs-plus.zip\").extractall(\".\")"
    cp /r/swift-heretic-run-config.json /dst/install/strata-swift-heretic-iq4_xs-plus.json'
```

Served model name is `swift-1.5-heretic-iq4_xs-plus`; suffixes `:off`, `:low`, `:medium` and
`:high` choose reasoning effort.
