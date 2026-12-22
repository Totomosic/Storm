#!/usr/bin/env python3
"""Offline GNU C++17 build. Initialize Storm's pinned spdlog submodule first."""
import argparse
import hashlib
import os
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def main():
    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=("engine", "trace", "probe"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--main", type=Path, help="probe only: independent main.cpp")
    parser.add_argument("--weights", type=Path, help="trusted local generated candidate C++ header")
    parser.add_argument("--spdlog", type=Path, default=root / "Storm-Lib/vendor/spdlog/include",
                        help="alternative include directory for the repository-pinned spdlog headers")
    parser.add_argument("-j", "--jobs", type=int, default=min(3, os.cpu_count() or 1))
    args = parser.parse_args()
    if args.jobs < 1 or (args.target == "probe") != bool(args.main):
        parser.error("use positive jobs and specify --main exactly when building a probe")
    if not (args.spdlog / "spdlog/spdlog.h").is_file():
        parser.error("missing pinned spdlog headers; run git submodule update --init or pass --spdlog")
    # Same digest convention as Storm Lab: name relative to the spdlog root,
    # followed by the raw SHA-256 digest of each original header.
    digest = hashlib.sha256()
    for src in sorted(args.spdlog.rglob("*")):
        if src.is_symlink():
            parser.error("unexpected symlink inside spdlog include directory")
        if src.is_file():
            digest.update(("include/" + src.relative_to(args.spdlog).as_posix()).encode())
            digest.update(hashlib.sha256(src.read_bytes()).digest())
    if digest.hexdigest() != "39095aeb98e13030098f737f0afb4ce22d7c27fb6df0b040312322caf0473543":
        parser.error("spdlog headers do not match Storm's pinned b2e3172 revision")
    if args.weights and not args.weights.is_file():
        parser.error("candidate header does not exist")
    out = args.output.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    lib = root / "Storm-Lib/src"
    cli = root / "Storm-Cli/src"
    sources = sorted(lib.glob("*.cpp"))
    if args.target == "trace":
        sources = [lib / (name + ".cpp") for name in ("Attacks", "Evaluation", "Format", "Kpk", "Position", "ZobristHash")]
        sources += [Path(__file__).with_name("trace.cpp")]
    elif args.target == "probe":
        sources += [args.main.resolve()]
    else:
        sources += sorted(cli.glob("*.cpp"))
    flags = ["g++", "-std=c++17", "-O2", "-DNDEBUG", "-DSTORM_PLATFORM_LINUX", "-DSTORM_BUILD_STATIC",
             "-DSTORM_DIST", "-pthread", "-I" + str(lib), "-I" + str(args.spdlog.resolve())]
    if args.target == "trace":
        flags.append("-DSTORM_TEXEL_TRACE")
    if args.weights:
        flags.append('-DSTORM_TEXEL_WEIGHTS_HEADER="' + str(args.weights.resolve()) + '"')
    # Use one precompiled header for fmt/spdlog rather than reparsing it in every translation unit.
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".texel-build-") as tmp:
        tmp = Path(tmp)
        header = tmp / "deps.hpp"
        header.write_text('#include "Logging.h"\n')
        subprocess.run(flags + ["-x", "c++-header", str(header), "-o", str(header) + ".gch"], check=True)

        def compile_unit(item):
            i, src = item
            obj = tmp / (str(i) + ".o")
            subprocess.run(flags + ["-include", str(header), "-c", str(src), "-o", str(obj)], check=True)
            return str(obj)

        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            objs = list(pool.map(compile_unit, enumerate(sources)))
        executable = tmp / "storm"
        subprocess.run(["g++", "-pthread", *objs, "-o", str(executable)], check=True)
        os.replace(executable, out)
    print(out)


if __name__ == "__main__":
    main()
