"""Fetch a Strata release's main engine package and chosen model-shape engine packages (for example q4_lite, Qwen4-35B-A3B's
engine) from its signed feed.

Upstream's tools/docker/fetch-engines.py always fetches the hy4, inkling2 and ling32 shape engines and never q4_lite. This
reuses its own pick, pick_shape and fetch_one, so every package gets the same checks (feed signature, archive size and
SHA-256, manifest hash, package signature, every file's hash). A package already unpacked in --out is checked, not fetched
again. Prints the main package folder, then one "shape:folder" line per shape, on stdout.

    python3 fetch-shape-engine.py --strata-source DIR --release-tag v0.2.26 --flavor cuda13 --shape q4_lite --out DIR
"""
from __future__ import annotations

import argparse
import importlib.util
import shutil
import sys
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--strata-source", type=Path, required=True, help="the upstream Strata checkout of the same release")
    ap.add_argument("--release-tag", required=True)
    ap.add_argument("--repo", default="Niko1221/Strata")
    ap.add_argument("--flavor", default="cuda13")
    ap.add_argument("--shape", action="append", default=[], help="a shape engine to add (repeatable)")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()

    script = a.strata_source / "tools" / "docker" / "fetch-engines.py"
    spec = importlib.util.spec_from_file_location("fetch_engines", script)
    fe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fe)

    trusted = fe.signing.load_trusted_keys()
    try:
        feed = fe.feedmod.fetch(f"https://github.com/{a.repo}/releases/download/{a.release_tag}", trusted)
    except fe.feedmod.FeedError as exc:
        raise SystemExit(f"fetch-shape-engine: {exc}")
    main_pkg = fe.pick(feed, a.flavor)
    if main_pkg is None:
        raise SystemExit(f"fetch-shape-engine: the feed has no engine package for {a.flavor}")
    fe.log(f"{a.flavor}: {main_pkg.label} ({main_pkg.url})")
    lines = [str(fe.fetch_one(feed, main_pkg, a.out, trusted))]
    for shape in a.shape:
        pkg = fe.pick_shape(feed, shape, a.flavor, main_pkg)
        if pkg is None:
            raise SystemExit(f"fetch-shape-engine: the feed has no {shape} package for {a.flavor}")
        fe.log(f"{a.flavor} [{shape}]: {pkg.label} ({pkg.url})")
        lines.append(f"{shape}:{fe.fetch_one(feed, pkg, a.out, trusted, subdir=f'shapes/{shape}')}")
    shutil.rmtree(a.out / ".partial", ignore_errors=True)
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
