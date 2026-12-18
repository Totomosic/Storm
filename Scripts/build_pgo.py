#!/usr/bin/env python3
"""Build a separate profile-guided, classical Storm CLI with native GCC on Linux x86-64."""
import argparse
import os
import platform
import re
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

TRAINING = (
    'startpos',
    'fen r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1',
    'fen r1bq1rk1/2p1b1pp/p1n1p3/1p1pPp2/3P1P2/P1P2N2/1P1N2PP/R1BQR1K1 w - - 0 1',
    'fen 8/5pk1/5qp1/6P1/4Q3/6K1/5P2/8 w - - 12 40',
    'fen 6k1/p4p1p/1p2p1p1/2p1P3/3P2PP/2P2K2/PP6/8 b - - 1 32',
    'fen 8/r3r3/5Q2/6K1/8/8/4k3/5n1N w - - 0 1',
    'fen 2r3k1/1p3p1p/p3b1p1/P3P3/2PN1P2/1P4PK/7P/2R5 w - - 0 29',
    'fen 8/P6p/6k1/8/2p5/4K3/8/8 w - - 0 1',
)

def train(exe, cwd):
    # Interactive UCI: wait for each bestmove before replacing its position.
    engine = subprocess.Popen([exe], cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    def send(cmd):
        engine.stdin.write(cmd + "\n")
        engine.stdin.flush()
    def wait_for(token):
        for line in engine.stdout:
            if line.startswith(token):
                return line.strip()
        raise RuntimeError("Training engine stopped before " + token)
    def expired(*_):
        raise TimeoutError("Training engine did not finish within 5 minutes.")
    old = signal.signal(signal.SIGALRM, expired)
    signal.alarm(300)
    try:
        send("uci")
        wait_for("uciok")
        send("setoption name Hash value 16")
        send("setoption name Threads value 1")
        for position in TRAINING:
            send("ucinewgame")
            send("isready")
            wait_for("readyok")
            send("position " + position)
            send("go nodes 240000")
            reply = wait_for("bestmove")
            moves = reply.split()
            if len(moves) < 2 or not re.fullmatch(r"[a-h][1-8][a-h][1-8][qrbn]?", moves[1]):
                raise RuntimeError("Training search did not return a move: " + reply)
            print(reply, flush=True)
        send("quit")
        if engine.wait(timeout=10) != 0:
            raise RuntimeError("Training engine failed to flush its profile.")
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)
        if engine.poll() is None:
            engine.kill()
        engine.wait()
        engine.stdin.close()
        engine.stdout.close()

def make_safe_temp(path):
    # GNU make expands its command variables before handing them to its shell.
    # Only unexceptional absolute paths are accepted for the profile flags.
    return bool(re.fullmatch(r"/[A-Za-z0-9/._-]+", os.fspath(path)))


def publish(exe, output):
    # A partially copied executable should not appear at the final path.
    # A same-directory hard link atomically publishes only if the name is free.
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = None
    try:
        with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".storm-pgo-", delete=False) as staged:
            staging = Path(staged.name)
            with exe.open("rb") as source:
                shutil.copyfileobj(source, staged)
            staged.flush()
            os.fchmod(staged.fileno(), exe.stat().st_mode & 0o777)
            os.fsync(staged.fileno())
        os.link(staging, output)
    finally:
        if staging is not None:
            staging.unlink(missing_ok=True)


def main():
    root = Path(__file__).resolve().parents[1]
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, default=root/"bin"/"pgo"/"Storm-Cli")
    p.add_argument("-j", "--jobs", type=int, default=1, help="parallel compiler jobs (default: 1)")
    a = p.parse_args()
    if a.jobs < 1:
        p.error("jobs must be positive")
    if platform.system() != "Linux" or platform.machine().lower() not in ("x86_64", "amd64"):
        p.error("this recipe is for native Linux x86-64; use the normal build on other targets")
    output = a.output.absolute()
    if os.path.lexists(output):
        p.error("output already exists; choose a new path with --output")
    srcs = [root/"Makefile", root/"Storm-Lib"/"Makefile", root/"Storm-Cli"/"Makefile"]
    if not all(f.is_file() for f in srcs):
        p.error("generate the ordinary Linux Makefiles first: bash Scripts/Linux-GenProjects.sh")
    if not (root/"Storm-Lib"/"vendor"/"spdlog"/"include"/"spdlog"/"spdlog.h").is_file():
        p.error("Storm's spdlog submodule is missing (see README).")
    cpp = "g++"
    cppmac = subprocess.check_output([cpp, "-dM", "-E", "-x", "c++", "-"], input=b"")
    if b"__GNUC__" not in cppmac or b"__clang__" in cppmac:
        p.error("g++ must be GNU C++ (not clang)")
    with tempfile.TemporaryDirectory(prefix="storm-pgo-") as temp:
        tmp = Path(temp)
        profiles = tmp/"profiles"
        profiles.mkdir()
        if not make_safe_temp(tmp):
            p.error("temporary directory must be an absolute path using only ASCII letters, digits, / . _ and -")
        shutil.copy2(root/"Makefile", tmp/"Makefile")
        for project in ("Storm-Lib", "Storm-Cli"):
            dest = tmp/project
            dest.mkdir()
            shutil.copy2(root/project/"Makefile", dest/"Makefile")
            shutil.copytree(root/project/"src", dest/"src")
        deps = tmp/"Storm-Lib"/"vendor"/"spdlog"
        deps.mkdir(parents=True)
        shutil.copytree(root/"Storm-Lib"/"vendor"/"spdlog"/"include", deps/"include")
        exe = tmp/"bin"/"Dist-linux-x86_64"/"Storm-Cli"/"Storm-Cli"
        for stage in ("generate", "use"):
            args = f"-fprofile-{stage}={profiles}"
            flags = args if stage == "generate" else args + " -fprofile-partial-training -Werror=missing-profile -Werror=coverage-mismatch"
            subprocess.run(["make", "-B", "-j" + str(a.jobs), "config=dist", "CXX="+cpp,
                            "CXXFLAGS="+flags, "LDFLAGS="+args, "Storm-Cli"], cwd=tmp, check=True)
            if stage == "generate":
                train(exe, tmp)
                if not any(profiles.glob("*.gcda")):
                    raise RuntimeError("Training generated no profiles")
        publish(exe, output)
        print("Profile-guided Storm CLI: " + str(output))

if __name__ == "__main__":
    main()
