"""Put Qwen's original BF16 tensors back into a Strata Qwen4-35B-A3B pack.

Strata builds the q4_lite pack from Unsloth's UD-Q4_K_XL GGUF, which stores some small tensors as Q8_0. The
engine wants these 302 tensors in BF16, so the pack holds Q8_0 values widened to BF16: 240 hyper-connection
projections (hc_attn/hc_ffn down, up, inject), the two output_hc ones and the 60 linear-attention a/b
projections (ssm_alpha, ssm_beta). The pack's conversions.json marks them as lossy. The original BF16 tensors
are in Qwen's safetensors repo; this tool fetches only those byte ranges (about 660 MiB, not 70 GB) and writes
them over the widened ones, at the same offsets and sizes.

Run inside the Strata image, with the entry's volume at /data and the model folder at /models:

  fetch              download the original tensors into --cache (skips files already there)
  patch [--write]    check every tensor against the pack, then write (without --write: check only)
  restore            put the pre-patch dense.bin back

The check refuses to write if any tensor differs from the pack's widened copy by more than 2% of its range:
the difference must look like Q8_0 rounding, or the name mapping is wrong. ssm_alpha/ssm_beta are stored
with their 32 heads reordered (even heads first, then odd); the patch applies that order.

patch keeps the pre-patch file as dense.bin.q8bf16 and writes bf16-originals.json beside it. If dense.bin
changes later (setup rebuilt the pack), the old backup is replaced by the new pack's file before patching.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor

# Strata's pinned revision of the official repo (the same one its MTP fetch uses).
REPO = "Qwen/Qwen4-35B-A3B"
REVISION = "849378c8db0d4537b7c6731738147378729d8920"
BASE_URL = f"https://huggingface.co/{REPO}/resolve/{REVISION}/"
DEFAULT_PACK = "/data/Strata-data/packs/qwen4-35b-a3b-ud-q4_k_xl"
DEFAULT_CACHE = "/models/bf16-originals"
BACKUP = "dense.bin.q8bf16"
MANIFEST = "bf16-originals.json"
MAX_RELATIVE_DIFF = 0.02
LM = "model.language_model."
HC_PART = {"hc_attn": "attn_hyper_connection", "hc_ffn": "mlp_hyper_connection"}
HC_KIND = {"down": "input_mix_weight_down", "up": "input_mix_weight_up", "inject": "block_inject_weight"}
SSM_KIND = {"ssm_alpha": "in_proj_a", "ssm_beta": "in_proj_b"}
BLOCK_RE = re.compile(r"blk\.(\d+)\.(.+)\.weight$")


def hf_name(gguf_name: str) -> str:
    """The safetensors name of a pack (GGUF-style) tensor name."""
    if gguf_name.startswith("output_hc_"):
        return f"{LM}hyper_connection_mixer.input_mix_weight_{gguf_name[len('output_hc_'):-len('.weight')]}.weight"
    m = BLOCK_RE.match(gguf_name)
    if not m:
        raise ValueError(f"unexpected tensor name {gguf_name}")
    layer, rest = m.group(1), m.group(2)
    for prefix, part in HC_PART.items():
        if rest.startswith(prefix + "_"):
            return f"{LM}layers.{layer}.{part}.{HC_KIND[rest[len(prefix) + 1:]]}.weight"
    return f"{LM}layers.{layer}.linear_attn.{SSM_KIND[rest]}.weight"


def http_get(name: str, first: int | None = None, last: int | None = None) -> bytes:
    req = urllib.request.Request(BASE_URL + name, headers={"User-Agent": "strata-bf16-patch"})
    if first is not None:
        req.add_header("Range", f"bytes={first}-{last}")
    with urllib.request.urlopen(req, timeout=120) as r:
        if first is not None:
            content_range = r.headers.get("Content-Range", "")
            if r.status != 206 or not content_range.startswith(f"bytes {first}-{last}/"):
                raise IOError(f"{name}: expected bytes {first}-{last}, got {r.status} {content_range}")
        data = r.read()
    if first is not None and len(data) != last - first + 1:
        raise IOError(f"{name}: short read {len(data)} of {last - first + 1}")
    return data


def lossy_tensors(pack: str) -> list[str]:
    with open(os.path.join(pack, "conversions.json")) as f:
        return [t["name"] for t in json.load(f)["tensors"] if not t.get("exact")]


def pack_index(pack: str) -> dict[str, tuple[int, int]]:
    """name -> (offset, bytes) in dense.bin."""
    index = {}
    with open(os.path.join(pack, "index.txt")) as f:
        for line in f:
            if line.startswith("#"):
                continue
            fields = line.split()
            index[fields[0]] = (int(fields[3]), int(fields[4]))
    return index


def build_plan(pack: str) -> list[dict]:
    """Where each lossy tensor's original bytes are: shard and absolute byte range."""
    weight_map = json.loads(http_get("model.safetensors.index.json"))["weight_map"]
    names = lossy_tensors(pack)
    hf = {n: hf_name(n) for n in names}
    headers = {}
    for shard in sorted({weight_map[h] for h in hf.values()}):
        header_len = struct.unpack("<Q", http_get(shard, 0, 7))[0]
        headers[shard] = (8 + header_len, json.loads(http_get(shard, 8, 8 + header_len - 1)))
    plan = []
    for n in names:
        shard = weight_map[hf[n]]
        data_start, header = headers[shard]
        t = header[hf[n]]
        if t["dtype"] != "BF16":
            raise ValueError(f"{hf[n]} is {t['dtype']}, expected BF16")
        begin, end = t["data_offsets"]
        plan.append({"gguf": n, "hf": hf[n], "shard": shard, "first": data_start + begin,
                     "last": data_start + end - 1, "shape": t["shape"]})
    return plan


def cmd_fetch(args) -> None:
    plan = build_plan(args.pack)
    os.makedirs(args.cache, exist_ok=True)

    def fetch(item):
        out = os.path.join(args.cache, item["gguf"] + ".bin")
        size = item["last"] - item["first"] + 1
        if os.path.exists(out) and os.path.getsize(out) == size:
            return None
        error = None
        for _ in range(5):
            try:
                data = http_get(item["shard"], item["first"], item["last"])
                with open(out + ".part", "wb") as f:
                    f.write(data)
                os.replace(out + ".part", out)
                return None
            except (IOError, OSError) as ex:
                error = ex
        return f"{item['gguf']}: {error}"

    with ThreadPoolExecutor(8) as pool:
        failures = [r for r in pool.map(fetch, plan) if r]
    with open(os.path.join(args.cache, "plan.json"), "w") as f:
        json.dump({"repo": REPO, "revision": REVISION, "tensors": plan}, f, indent=1)
    total = sum(p["last"] - p["first"] + 1 for p in plan) / 2**20
    print(f"{len(plan) - len(failures)} of {len(plan)} tensors in {args.cache} ({total:.1f} MiB)")
    if failures:
        sys.exit("failed:\n  " + "\n  ".join(failures))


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


def cmd_patch(args) -> None:
    import numpy as np

    def as_float(raw: bytes):
        return (np.frombuffer(raw, dtype="<u2").astype(np.uint32) << 16).view(np.float32)

    with open(os.path.join(args.cache, "plan.json")) as f:
        plan = {p["gguf"]: p for p in json.load(f)["tensors"]}
    names = lossy_tensors(args.pack)
    missing = [n for n in names if n not in plan]
    if missing:
        sys.exit(f"{len(missing)} lossy tensors are not in {args.cache}/plan.json (run fetch): {missing[:3]}")
    index = pack_index(args.pack)
    source = pre_patch_source(args.pack)
    writes = []
    worst = 0.0
    with open(source, "rb") as src:
        for n in names:
            offset, size = index[n]
            with open(os.path.join(args.cache, n + ".bin"), "rb") as f:
                raw = np.frombuffer(f.read(), dtype="<u2")
            if raw.nbytes != size:
                sys.exit(f"{n}: {raw.nbytes} bytes downloaded, the pack holds {size}")
            if n.endswith(("ssm_alpha.weight", "ssm_beta.weight")):
                heads = plan[n]["shape"][0]
                order = np.r_[0:heads:2, 1:heads:2]
                raw = raw.reshape(heads, -1)[order].reshape(-1)
            src.seek(offset)
            current, original = as_float(src.read(size)), as_float(raw.tobytes())
            relative = float(np.abs(current - original).max() / np.abs(original).max())
            worst = max(worst, relative)
            if relative > MAX_RELATIVE_DIFF:
                sys.exit(f"refused: {n} differs by {relative:.3f} of its range; nothing written")
            writes.append((offset, raw.tobytes()))
    print(f"{len(writes)} tensors checked against {os.path.basename(source)}, worst relative difference {worst:.4f}")
    if not args.write:
        print("check only; add --write to patch")
        return
    dense, backup = os.path.join(args.pack, "dense.bin"), os.path.join(args.pack, BACKUP)
    if source == dense:
        shutil.copy2(dense, backup)
        print(f"backup: {BACKUP}")
    else:
        shutil.copy2(backup, dense)  # start again from the pack's own file
    with open(dense, "r+b") as f:
        for offset, data in writes:
            f.seek(offset)
            f.write(data)
    digest = sha256_file(dense)
    with open(os.path.join(args.pack, MANIFEST), "w") as f:
        json.dump({"what": "Q8_0-widened tensors replaced by the original BF16", "repo": REPO, "revision": REVISION,
                   "tensors": names, "ssm_head_order": "even heads first, then odd", "backup": BACKUP,
                   "backup_sha256": sha256_file(backup), "dense_sha256": digest}, f, indent=1)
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
    parser.add_argument("--pack", default=DEFAULT_PACK)
    parser.add_argument("--cache", default=DEFAULT_CACHE, help="where the downloaded tensors are kept")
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
