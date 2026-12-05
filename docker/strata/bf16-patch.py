"""Put the original BF16 tensors back into a Strata pack built from an Unsloth UD GGUF.

Unsloth's UD quants store some small tensors as Q8_0: on Qwen4-35B-A3B the hyper-connection projections and
ssm_alpha/ssm_beta (302), on Qwen3.8 Flash Next the hyper-connection down/up projections and ple_value (195).
Strata's engine wants them in BF16, so setup (`--compat-bf16`) widens the Q8_0 values to BF16 and the pack
carries their quantization error. The pack's conversions.json lists them as lossy, Q8_0 to BF16; other lossy
conversions (Qwen3.8's ple_conv1d, F32 to F16) are left alone.

The source is the BF16 GGUF that Unsloth publishes in the same repo, at the same revision as the quant: the
same converter wrote both, so names and layouts match the pack, except for tensors the GGUF fuses and Strata
splits by rows (FUSED). This tool fetches only those tensors' byte ranges (hundreds of MiB, not the 100+ GB
BF16 GGUF) and writes them over the widened ones in dense.bin, at the same offsets and sizes.

Run inside the Strata image, with the entry's volume at /data and the model folder at /models:

  fetch              download the tensors into --cache (skips files already there), then run the checks
  patch [--write]    run the checks, then write (without --write: check only)
  restore            put the pre-patch dense.bin back

Checks, per tensor, before anything is written: the quant in the model folder still holds the bytes the pack
was built from (conversions.json's sha256); each of its Q8_0 block scales equals fp16(amax / 127) of the BF16
block (a scale depends on the exact largest of its 32 values, so only the tensor Unsloth quantized matches
them all); and the BF16 tensor is within Q8_0 rounding of the pack's copy (2% of its range).

patch keeps the pre-patch file as dense.bin.q8bf16 and writes bf16-originals.json beside it. If dense.bin
changes later (setup rebuilt the pack), the old backup is replaced by the new pack's file before patching.
"""
import argparse
import hashlib
import json
import os
import shutil
import struct
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import numpy as np

# pack directory name -> (Unsloth GGUF repo, revision): the revision Strata pins for the quant.
SOURCES = {
    "qwen4-35b-a3b-ud-q4_k_xl": ("unsloth/Qwen4-35B-A3B-GGUF", "85a51187d937d87d799be9a10fa30732ee31432c"),
    "unsloth-ud-q4_k_xl": ("unsloth/Qwen3.8-Flash-Next-GGUF", "38bb39ee97821de2c9009abb7e93950eec396e66"),
}
# Tensors the GGUF stores fused and Strata splits into contiguous row slices, in this order (checked byte for
# byte against Strata's own split on Qwen4: down = rows 0-255 and inject = 256-259, beta = 0-31, alpha = 32-63).
FUSED = {
    "hc_attn_down_inject": ("hc_attn_down", "hc_attn_inject"),
    "hc_ffn_down_inject": ("hc_ffn_down", "hc_ffn_inject"),
    "ssm_beta_alpha": ("ssm_beta", "ssm_alpha"),
}
PART_OF = {child: (parent, children) for parent, children in FUSED.items() for child in children}
BF16_DIR = "BF16"
BACKUP = "dense.bin.q8bf16"
MANIFEST = "bf16-originals.json"
PLAN = "plan.json"
MAX_RELATIVE_DIFF = 0.02
GGUF_F32, GGUF_BF16 = 0, 30
HEADER_CHUNK = 8 << 20


def http_get(url: str, first: int | None = None, last: int | None = None) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "strata-bf16-patch"})
    if first is not None:
        req.add_header("Range", f"bytes={first}-{last}")
    with urllib.request.urlopen(req, timeout=120) as r:
        if first is not None:
            content_range = r.headers.get("Content-Range", "")
            if r.status != 206 or not content_range.startswith(f"bytes {first}-"):
                raise IOError(f"{url}: expected bytes {first}-{last}, got {r.status} {content_range}")
        data = r.read()
    if first is not None and last is not None and len(data) > last - first + 1:
        data = data[: last - first + 1]
    return data


class RemoteReader:
    """Sequential reader over the start of a remote file, fetched in chunks (enough for a GGUF header)."""

    def __init__(self, url: str, size: int):
        self.url, self.size, self.buf, self.pos = url, size, bytearray(), 0

    def read(self, n: int) -> bytes:
        while len(self.buf) < self.pos + n:
            first = len(self.buf)
            last = min(self.size, first + max(HEADER_CHUNK, self.pos + n - first)) - 1
            self.buf += http_get(self.url, first, last)
        out = bytes(self.buf[self.pos:self.pos + n])
        self.pos += n
        return out

    def unpack(self, fmt: str):
        return struct.unpack("<" + fmt, self.read(struct.calcsize("<" + fmt)))[0]


SCALAR_SIZES = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}


def gguf_tensors(reader: RemoteReader) -> dict[str, tuple[list[int], int, int]]:
    """name -> (dims, ggml type, absolute byte offset) from a GGUF v3 header."""
    def string() -> str:
        return reader.read(reader.unpack("Q")).decode()

    def skip(value_type: int) -> None:
        if value_type == 8:
            string()
        elif value_type == 9:
            item_type, count = reader.unpack("I"), reader.unpack("Q")
            if item_type in SCALAR_SIZES:
                reader.read(SCALAR_SIZES[item_type] * count)
            else:
                for _ in range(count):
                    skip(item_type)
        else:
            reader.read(SCALAR_SIZES[value_type])

    if reader.read(4) != b"GGUF":
        raise ValueError(f"{reader.url} is not a GGUF file")
    reader.unpack("I")
    n_tensors, n_kv = reader.unpack("Q"), reader.unpack("Q")
    alignment = 32
    for _ in range(n_kv):
        key, value_type = string(), reader.unpack("I")
        if key == "general.alignment":
            alignment = reader.unpack("I")
        else:
            skip(value_type)
    infos = []
    for _ in range(n_tensors):
        name = string()
        dims = [reader.unpack("Q") for _ in range(reader.unpack("I"))]
        infos.append((name, dims, reader.unpack("I"), reader.unpack("Q")))
    data_start = (reader.pos + alignment - 1) // alignment * alignment
    return {name: (dims, ggml_type, data_start + offset) for name, dims, ggml_type, offset in infos}


def source_of(pack: str) -> tuple[str, str]:
    name = os.path.basename(os.path.normpath(pack))
    if name not in SOURCES:
        sys.exit(f"no BF16 source known for pack {name}; add it to SOURCES")
    return SOURCES[name]


def lossy_tensors(pack: str) -> list[dict]:
    """The Q8_0 tensors setup widened to BF16 (other lossy conversions, e.g. F32 to F16, are left alone)."""
    with open(os.path.join(pack, "conversions.json")) as f:
        return [t for t in json.load(f)["tensors"] if not t.get("exact")
                and t.get("src_type", "Q8_0") == "Q8_0" and t.get("dst_type", "BF16") == "BF16"]


def source_range(name: str, located: dict, index: dict) -> tuple[str, int, int, int]:
    """(shard, ggml type, first byte, element count) of a pack tensor in the BF16 GGUF, inside its fused parent if
    the GGUF fuses it. Row counts come from the pack's own sizes."""
    if name in located:
        path, dims, ggml_type, offset = located[name]
        return path, ggml_type, offset, int(np.prod(dims))
    prefix, base = name.rsplit(".", 2)[0], name.rsplit(".", 2)[1]
    if base not in PART_OF:
        sys.exit(f"{name} is not in the BF16 GGUF")
    parent, children = PART_OF[base]
    path, dims, ggml_type, offset = located[f"{prefix}.{parent}.weight"]
    width = 2 if ggml_type == GGUF_BF16 else 4
    row = dims[0]
    rows = {c: index[f"{prefix}.{c}.weight"][1] // 2 // row for c in children}
    if sum(rows.values()) != int(np.prod(dims[1:])):
        sys.exit(f"{prefix}.{parent}: {dims[1:]} rows, its parts {rows} in the pack do not add up")
    start = sum(rows[c] for c in children[:children.index(base)])
    return path, ggml_type, offset + start * row * width, rows[base] * row


def pack_index(pack: str) -> dict[str, tuple[int, int]]:
    """name -> (offset, bytes) in dense.bin."""
    index = {}
    with open(os.path.join(pack, "index.txt")) as f:
        for line in f:
            if not line.startswith("#"):
                fields = line.split()
                index[fields[0]] = (int(fields[3]), int(fields[4]))
    return index


def bf16_to_f32(u16: np.ndarray) -> np.ndarray:
    return (u16.astype(np.uint32) << 16).view(np.float32)


class LocalReader(RemoteReader):
    """The same header reader over a local file."""

    def __init__(self, path: str):
        self.url, self.file, self.pos = path, open(path, "rb"), 0

    def read(self, n: int) -> bytes:
        self.file.seek(self.pos)
        data = self.file.read(n)
        self.pos += n
        return data


Q8_0_BLOCK = np.dtype([("d", "<f2"), ("q", "i1", 32)])


class SourceProof:
    """Per tensor: the local quant still holds the bytes the pack was built from (conversions.json's sha256), and
    each of its Q8_0 block scales equals fp16(amax / 127) of the BF16 block about to be written. A scale depends
    on the exact largest value of its 32, so only the tensor Unsloth quantized matches every block."""

    def __init__(self, models: str):
        self.models, self.headers = models, {}

    def blocks(self, conversion: dict) -> np.ndarray:
        path = os.path.join(self.models, conversion["shard"])
        if not os.path.exists(path):
            sys.exit(f"{path} is missing: mount the model folder the pack was built from at --models")
        if path not in self.headers:
            self.headers[path] = gguf_tensors(LocalReader(path))
        dims, ggml_type, offset = self.headers[path][conversion["name"]]
        if ggml_type != 8:
            sys.exit(f"{conversion['name']} is type {ggml_type} in {conversion['shard']}, expected Q8_0")
        with open(path, "rb") as f:
            f.seek(offset)
            raw = f.read(int(np.prod(dims)) // 32 * Q8_0_BLOCK.itemsize)
        if conversion.get("source_sha256") and hashlib.sha256(raw).hexdigest() != conversion["source_sha256"]:
            sys.exit(f"{conversion['name']}: {conversion['shard']} is not the file the pack was built from")
        return np.frombuffer(raw, dtype=Q8_0_BLOCK)

    def scales_match(self, conversion: dict, original: np.ndarray) -> bool:
        amax = np.abs(bf16_to_f32(original).reshape(-1, 32)).max(1)
        return bool(np.array_equal(self.blocks(conversion)["d"], (amax / np.float32(127)).astype(np.float16)))


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 24), b""):
            h.update(chunk)
    return h.hexdigest()


def pre_patch_source(pack: str) -> str:
    """The file holding the pack's own widened tensors: the backup while dense.bin is our patched file."""
    dense, backup, manifest = (os.path.join(pack, n) for n in ("dense.bin", BACKUP, MANIFEST))
    if os.path.exists(backup) and os.path.exists(manifest):
        with open(manifest) as f:
            if json.load(f).get("dense_sha256") == sha256_file(dense):
                return backup
    return dense


def cmd_fetch(args) -> None:
    repo, revision = source_of(args.pack)
    base = f"https://huggingface.co/{repo}/resolve/{revision}/"
    listing = json.loads(http_get(f"https://huggingface.co/api/models/{repo}/tree/{revision}/{BF16_DIR}"))
    shards = sorted((e["path"], e["size"]) for e in listing if e["path"].endswith(".gguf"))
    if not shards:
        sys.exit(f"{repo}@{revision} has no {BF16_DIR}/*.gguf")
    located = {}
    for path, size in shards:
        for name, (dims, ggml_type, offset) in gguf_tensors(RemoteReader(base + path, size)).items():
            located[name] = (path, dims, ggml_type, offset)
    index = pack_index(args.pack)
    plan = []
    for t in lossy_tensors(args.pack):
        path, ggml_type, first, count = source_range(t["name"], located, index)
        if ggml_type not in (GGUF_BF16, GGUF_F32):
            sys.exit(f"{t['name']} is type {ggml_type} in the BF16 GGUF, expected BF16 or F32")
        width = 2 if ggml_type == GGUF_BF16 else 4
        plan.append({"name": t["name"], "shard": path, "first": first, "last": first + count * width - 1,
                     "type": "BF16" if ggml_type == GGUF_BF16 else "F32", "count": count})
    os.makedirs(args.cache, exist_ok=True)

    def fetch(item):
        out = os.path.join(args.cache, item["name"] + ".bin")
        if os.path.exists(out) and os.path.getsize(out) == item["count"] * 2:
            return None
        error = None
        for _ in range(5):
            try:
                data = http_get(base + item["shard"], item["first"], item["last"])
                if len(data) != item["last"] - item["first"] + 1:
                    raise IOError(f"short read {len(data)}")
                if item["type"] == "F32":
                    values = np.frombuffer(data, dtype="<u4")
                    if np.any(values & 0xFFFF):
                        return f"{item['name']}: F32 values that are not BF16-exact"
                    data = (values >> 16).astype("<u2").tobytes()
                with open(out + ".part", "wb") as f:
                    f.write(data)
                os.replace(out + ".part", out)
                return None
            except (IOError, OSError) as ex:
                error = ex
        return f"{item['name']}: {error}"

    with ThreadPoolExecutor(8) as pool:
        failures = [r for r in pool.map(fetch, plan) if r]
    if failures:
        sys.exit("failed:\n  " + "\n  ".join(failures))
    with open(os.path.join(args.cache, PLAN), "w") as f:
        json.dump({"repo": repo, "revision": revision, "pack": os.path.basename(os.path.normpath(args.pack)),
                   "tensors": plan}, f, indent=1)
    total = sum(os.path.getsize(os.path.join(args.cache, p["name"] + ".bin")) for p in plan) / 2**20
    print(f"{len(plan)} tensors from {repo}@{revision[:8]} in {args.cache} ({total:.1f} MiB)")
    worst = check(args.pack, args.cache, args.models, [p["name"] for p in plan])
    print(f"source proof passed for all {len(plan)}: every Q8_0 scale of the quant comes from these BF16 tensors; "
          f"worst relative difference to the pack {worst:.4f}")


def check(pack: str, cache: str, models: str, names: list[str]) -> float:
    """Exits unless every tensor passes the source proof and sits within Q8_0 rounding of the pack's copy; returns
    the worst relative difference."""
    index = pack_index(pack)
    conversions = {t["name"]: t for t in lossy_tensors(pack)}
    proof = SourceProof(models)
    worst = 0.0
    with open(pre_patch_source(pack), "rb") as src:
        for name in names:
            offset, size = index[name]
            original = np.fromfile(os.path.join(cache, name + ".bin"), dtype="<u2")
            if original.nbytes != size:
                sys.exit(f"{name}: {original.nbytes} bytes downloaded, the pack holds {size}")
            if not proof.scales_match(conversions[name], original):
                sys.exit(f"refused: {name}: the Q8_0 scales in {conversions[name]['shard']} do not come from this "
                         "BF16 tensor; nothing written")
            src.seek(offset)
            current, orig = bf16_to_f32(np.frombuffer(src.read(size), dtype="<u2")), bf16_to_f32(original)
            relative = float(np.abs(current - orig).max() / max(float(np.abs(orig).max()), 1e-30))
            if relative > MAX_RELATIVE_DIFF:
                sys.exit(f"refused: {name} differs by {relative:.3f} of its range; nothing written")
            worst = max(worst, relative)
    return worst


def cmd_patch(args) -> None:
    with open(os.path.join(args.cache, PLAN)) as f:
        stored = json.load(f)
    wanted = (os.path.basename(os.path.normpath(args.pack)), *source_of(args.pack))
    if not isinstance(stored, dict) or (stored.get("pack"), stored.get("repo"), stored.get("revision")) != wanted:
        sys.exit(f"{args.cache}/{PLAN} was not fetched for this pack from {wanted[1]}@{wanted[2][:8]}: run fetch")
    plan = {p["name"]: p for p in stored["tensors"]}
    names = [t["name"] for t in lossy_tensors(args.pack)]
    missing = [n for n in names if n not in plan]
    if missing:
        sys.exit(f"{len(missing)} lossy tensors are not in {args.cache}/{PLAN} (run fetch): {missing[:3]}")
    worst = check(args.pack, args.cache, args.models, names)
    source = pre_patch_source(args.pack)
    print(f"{len(names)} tensors pass the source proof; worst relative difference to {os.path.basename(source)} "
          f"{worst:.4f}")
    if not args.write:
        print("check only; add --write to patch")
        return
    dense, backup = os.path.join(args.pack, "dense.bin"), os.path.join(args.pack, BACKUP)
    if source == dense:
        shutil.copy2(dense, backup)
        print(f"backup: {BACKUP}")
    else:
        shutil.copy2(backup, dense)  # start again from the pack's own file
    index = pack_index(args.pack)
    with open(dense, "r+b") as f:
        for n in names:
            f.seek(index[n][0])
            with open(os.path.join(args.cache, n + ".bin"), "rb") as src:
                f.write(src.read())
    digest = sha256_file(dense)
    with open(os.path.join(args.pack, MANIFEST), "w") as f:
        json.dump({"what": "Q8_0-widened tensors replaced by the original BF16", "repo": stored["repo"],
                   "revision": stored["revision"], "source": f"{BF16_DIR}/*.gguf", "tensors": names,
                   "backup": BACKUP, "backup_sha256": sha256_file(backup),
                   "dense_sha256": digest}, f, indent=1)
    print(f"patched dense.bin sha256 {digest}")


def cmd_restore(args) -> None:
    dense, backup = os.path.join(args.pack, "dense.bin"), os.path.join(args.pack, BACKUP)
    if not os.path.exists(backup):
        sys.exit(f"no {BACKUP} in {args.pack}")
    shutil.copy2(backup, dense)
    manifest = os.path.join(args.pack, MANIFEST)
    if os.path.exists(manifest):
        os.remove(manifest)
    print(f"restored dense.bin sha256 {sha256_file(dense)}; {BACKUP} kept")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--pack", required=True, help="the pack directory, e.g. /data/Strata-data/packs/<name>")
    parser.add_argument("--cache", default="/models/bf16-originals", help="where the downloaded tensors are kept")
    parser.add_argument("--models", default="/models", help="the model folder holding the quant the pack was built from")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("fetch").set_defaults(func=cmd_fetch)
    patch = sub.add_parser("patch")
    patch.add_argument("--write", action="store_true")
    patch.set_defaults(func=cmd_patch)
    sub.add_parser("restore").set_defaults(func=cmd_restore)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
