"""Controlled native build of published Storm commits.

The server must run as a dedicated unprivileged user. Production builds are
compiled in a namespaced sandbox; only fixed system compiler commands run.
No API or environment option disables the production build sandbox.
"""
from pathlib import Path
import fcntl
import hashlib
import json
import os
import platform
import re
import selectors
import shutil
import signal
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parent
REMOTE = "https://github.com/Totomosic/Storm.git"
GIT = "/usr/bin/git"
COMPILER = "/usr/bin/g++"
BWRAP = "/usr/bin/bwrap"
SPDLOG = ROOT / "deploy" / "spdlog"
SPDLOG_SHA = "b2e31721e8ea95905bc07948008941e98b5a9e84"
RECIPE = "linux-classical-cxx17-o2-v2"
FLAGS = ["-O2", "-std=c++17", "-pthread", "-DSTORM_PLATFORM_LINUX",
         "-DSTORM_BUILD_STATIC", "-DSTORM_DIST"]
HEX = re.compile(r"[0-9a-f]{7,40}\Z", re.ASCII)
MAX_SOURCE_BYTES = 32 * 1024 * 1024
MAX_SOURCE_FILES = 1024
MAX_CACHE = 24
MAX_CACHE_BYTES = 1024 * 1024 * 1024


class BuildError(RuntimeError):
    pass


def cancelled_check(cancelled):
    if cancelled():
        raise BuildError("Cancelled")


def _env():
    return {
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C",
        "HOME": "/nonexistent",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
    }


def _process_env(cmd):
    env = _env()
    # A deployment may require its administrator's HTTP proxy/CA for Git.
    # Do not propagate those variables or any credentials to C++ tools.
    if str(cmd[0]) == GIT:
        for key in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY",
                    "https_proxy", "http_proxy", "all_proxy", "no_proxy",
                    "SSL_CERT_FILE", "SSL_CERT_DIR"):
            if key in os.environ:
                env[key] = os.environ[key]
    return env


def _process(cmd, cancelled, *, log=None, timeout=300, cwd=None, bytes_output=False, input_data=None):
    """Non-shell subprocess, bounded output, cancellable whole process group."""
    cancelled_check(cancelled)
    p = subprocess.Popen([str(x) for x in cmd], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE if bytes_output else subprocess.STDOUT,
                         stdin=subprocess.PIPE if input_data is not None else subprocess.DEVNULL,
                         cwd=cwd, env=_process_env(cmd), start_new_session=True)
    if input_data is not None:
        p.stdin.write(input_data)
        p.stdin.close()
    deadline = time.monotonic() + timeout
    out = bytearray()
    err = bytearray()
    pending = bytearray()
    limit = MAX_SOURCE_BYTES if bytes_output else 4*1024*1024
    sel = selectors.DefaultSelector()
    sel.register(p.stdout, selectors.EVENT_READ, out)
    if p.stderr is not None:
        sel.register(p.stderr, selectors.EVENT_READ, err)
    try:
        while sel.get_map():
            cancelled_check(cancelled)
            if time.monotonic() > deadline:
                raise BuildError("Build operation timed out")
            for key, _ in sel.select(0.2):
                d = os.read(key.fileobj.fileno(), 65536)
                if not d:
                    sel.unregister(key.fileobj)
                    continue
                if len(key.data) + len(d) > limit:
                    raise BuildError("Build operation exceeded output limit")
                key.data.extend(d)
                if log:
                    pending.extend(d)
                    while b"\n" in pending:
                        a, _, b = pending.partition(b"\n")
                        pending = bytearray(b)
                        if a:
                            log(a.decode("utf-8", errors="replace")[:4000])
        while p.poll() is None:
            cancelled_check(cancelled)
            if time.monotonic() > deadline:
                raise BuildError("Build operation timed out")
            time.sleep(.1)
        if log and pending:
            log(pending.decode("utf-8", errors="replace")[:4000])
        if p.returncode:
            tail = (err if bytes_output else out)[-1200:].decode("utf-8", errors="replace")
            raise BuildError(f"Build operation failed (exit {p.returncode}): {tail}")
        return bytes(out) if bytes_output else out.decode("utf-8", errors="replace")
    finally:
        sel.close()
        if p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGTERM)
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()
            except ProcessLookupError:
                pass
        p.stdout.close()
        if p.stderr:
            p.stderr.close()


def _git(repo, argv, cancelled, **kwargs):
    return _process([GIT, "-c", "protocol.file.allow=never",
                     "-c", "protocol.ext.allow=never",
                     "-c", "core.hooksPath=/dev/null",
                     "-c", "http.followRedirects=false",
                     "--git-dir", str(repo), *argv], cancelled, **kwargs)


def _sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def _dependency_digest():
    h = hashlib.sha256()
    if (SPDLOG / "REVISION").read_text().strip() != SPDLOG_SHA:
        raise BuildError("Invalid packaged spdlog dependency")
    for p in sorted((SPDLOG / "include").rglob("*")):
        if p.is_symlink():
            raise BuildError("Unexpected spdlog dependency symlink")
        if p.is_file():
            h.update(str(p.relative_to(SPDLOG)).encode())
            h.update(bytes.fromhex(_sha(p)))
    return h.hexdigest()


def _resolve(repo, candidate, cancelled, log):
    if not isinstance(candidate, str) or not HEX.fullmatch(candidate.lower()):
        raise BuildError("Candidate must be 7–40 hexadecimal commit characters")
    candidate = candidate.lower()
    if not (repo / "HEAD").exists():
        repo.mkdir(parents=True, exist_ok=False)
        _process([GIT, "-c", "core.hooksPath=/dev/null",
                  "init", "--bare", str(repo)], cancelled)
    log("Fetching current published Storm branches from GitHub")
    # Never fetch pull refs or use URLs provided by the API.
    _git(repo, ["fetch", "--prune", "--no-tags", "--no-recurse-submodules", REMOTE,
                "+refs/heads/*:refs/remotes/origin/*"], cancelled, log=log, timeout=900)
    baseline = _git(repo, ["rev-parse", "--verify", "refs/remotes/origin/codex^{commit}"], cancelled).strip()
    resolved = _git(repo, ["rev-parse", "--verify", candidate + "^{commit}"], cancelled).strip()
    if not re.fullmatch(r"[0-9a-f]{40}", baseline) or not re.fullmatch(r"[0-9a-f]{40}", resolved):
        raise BuildError("Unexpected commit ID")
    refs = _git(repo, ["for-each-ref", "--format=%(objectname)",
                       "refs/remotes/origin/"], cancelled).splitlines()
    # Reject stale unreachable objects: cached objects from removed branches
    # must not become executable simply by knowing their SHA.
    reachable = False
    for tip in refs:
        if tip == resolved:
            reachable = True
            break
        try:
            _git(repo, ["merge-base", "--is-ancestor", resolved, tip], cancelled)
            reachable = True
            break
        except BuildError as e:
            cancelled_check(cancelled)
            if not str(e).startswith("Build operation failed (exit 1):"):
                raise
    if not reachable:
        raise BuildError("Candidate isn't reachable from any current published Storm branch")
    return baseline, resolved


def _extract(repo, revision, src, cancelled):
    """No checkout, attributes/filter execution, links, or repository scripts."""
    raw = _git(repo, ["ls-tree", "-rz", revision, "--",
               "Storm-Lib/src", "Storm-Cli/src", "Storm-Lib/vendor/spdlog"],
               cancelled, bytes_output=True)
    n = 0
    total = 0
    modules = 0
    for entry in raw.split(b"\0"):
        if not entry:
            continue
        metadata, path = entry.split(b"\t", 1)
        mode, kind, obj = metadata.decode("ascii").split(" ")
        name = path.decode("ascii")
        if name == "Storm-Lib/vendor/spdlog":
            if kind != "commit" or mode != "160000" or obj != SPDLOG_SHA:
                raise BuildError("Unsupported spdlog revision; update the Lab's trusted dependency explicitly")
            modules += 1
            continue
        seg = name.split("/")
        if (len(seg)<3 or seg[0] not in {"Storm-Lib","Storm-Cli"} or seg[1]!="src"
                or any(not re.fullmatch(r"[A-Za-z0-9_.-]+", s) or s in {".",".."} for s in seg)):
            raise BuildError("Unsupported source path")
        if kind != "blob" or mode != "100644":
            raise BuildError("Only regular, non-executable source files are accepted")
        if Path(name).suffix not in {".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh", ".inc", ".inl"}:
            raise BuildError(f"Unsupported source file: {name}")
        n += 1
        if n > MAX_SOURCE_FILES:
            raise BuildError("Too many source files")
        size = int(_git(repo, ["cat-file", "-s", obj], cancelled).strip())
        if size < 0 or total + size > MAX_SOURCE_BYTES:
            raise BuildError("Source size too large")
        if "nnue" in name.lower():
            raise BuildError("NNUE sources are not supported by classical Storm Lab")
        dst = src / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        contents = _git(repo, ["cat-file", "blob", obj], cancelled,
                        bytes_output=True)
        if len(contents) != size:
            raise BuildError("Source length mismatch")
        if b"Use NNUE" in contents or b"nnue_network" in contents.lower():
            raise BuildError("NNUE-capable sources are not supported by classical Storm Lab")
        dst.write_bytes(contents)
        total += size
    if not modules:
        raise BuildError("Missing trusted spdlog submodule reference")
    if not (src / "Storm-Cli/src/main.cpp").is_file():
        raise BuildError("Unsupported Storm source layout")


def _sandbox_command(src, work, sources):
    from lab_exec import bwrap_command
    argv=[COMPILER, *FLAGS, "-I/src/Storm-Lib/src", "-I/src/Storm-Cli/src",
          "-I/deps", *["/src/" + str(p.relative_to(src)) for p in sources],
          "-o", "/out/storm"]
    return bwrap_command(ro=[(str(src), "/src"),
                             (str(SPDLOG / "include"), "/deps")],
                         rw=[(str(work), "/out")],
                         argv=argv, chdir="/out")


def _probe_command(bin_path):
    from lab_exec import bwrap_command
    return bwrap_command(ro=[(str(bin_path), "/storm")], rw=[],
                         argv=["/storm"], chdir="/tmp")

def _probe(bin_path, cancelled):
    result = _process(_probe_command(bin_path), cancelled, timeout=20,
                      input_data=b"uci\nquit\n")
    if "uciok" not in result.splitlines() or "nnue" in result.lower():
        raise BuildError("Build is not a classical UCI engine")
    return result

def _compile(repo, revision, cache, compiler, dep, log, cancelled):
    identity = dict(sha=revision, recipe=RECIPE, flags=FLAGS,
                    compiler=compiler, architecture=platform.machine(),
                    spdlog_sha=SPDLOG_SHA, spdlog_headers_sha256=dep)
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    final = cache / key
    def validate():
        try:
            m = json.loads((final / "metadata.json").read_text())
            return m if all(m.get(k)==v for k,v in identity.items()) and _sha(final / "storm")==m.get("binary_sha256") else None
        except (OSError,ValueError,KeyError):
            return None
    if final.exists():
        m=validate()
        if m is None:
            raise BuildError("Build cache is invalid; administrator must inspect/remove it")
        log(f"Reusing verified cached binary {revision[:12]}")
        return final / "storm", dict(m, cached=True)
    cached=[p for p in cache.iterdir() if p.is_dir() and re.fullmatch(r"[0-9a-f]{64}",p.name)]
    if len(cached)>=MAX_CACHE or sum((p/"storm").stat().st_size for p in cached if (p/"storm").is_file())>MAX_CACHE_BYTES:
        raise BuildError("Build cache limit reached; administrator must remove old unreferenced artifacts")
    log(f"Building exact revision {revision} (GNU C++17, native {platform.machine()}, -O2)")
    with tempfile.TemporaryDirectory(prefix="build-", dir=cache) as t:
        tmp=Path(t); src=tmp/"src"; src.mkdir(); work=tmp/"output"; work.mkdir()
        _extract(repo,revision,src,cancelled)
        sources=sorted(p for p in src.rglob("*") if p.suffix in {".cpp",".cc",".cxx"})
        if not sources:
            raise BuildError("No supported C++ sources")
        log(f"Compiling {len(sources)} source files with the isolated native compiler")
        _process(_sandbox_command(src,work,sources), cancelled, log=log,
                 timeout=1800,cwd=work)
        bin=work/"storm"
        if not bin.is_file() or bin.is_symlink() or not 0 < bin.stat().st_size <= 50*1024*1024:
            raise BuildError("Compiler failed to produce expected executable")
        with bin.open("rb") as header:
            magic = header.read(4)
        if magic != b"\x7fELF":
            raise BuildError("Expected an ELF native binary")
        log("Checking native UCI handshake and classical engine capability inside sandbox")
        _probe(bin, cancelled)
        cancelled_check(cancelled)
        if sum((p/"storm").stat().st_size for p in cached if (p/"storm").is_file()) + bin.stat().st_size > MAX_CACHE_BYTES:
            raise BuildError("Build cache byte limit reached")
        metadata=dict(identity,cache_key=key,binary_sha256=_sha(bin),built_at=time.time())
        (work/"metadata.json").write_text(json.dumps(metadata,indent=2)+"\n")
        os.chmod(bin,0o555);os.chmod(work/"metadata.json",0o444)
        # Publish a complete directory by atomic rename.
        os.rename(work,final)
        log(f"Built {revision[:12]} sha256={metadata['binary_sha256'][:16]}...")
        return final/"storm", dict(metadata,cached=False)


def _includes_baseline(repo, baseline, head, cancelled):
    # Does this exact tested tree already incorporate the exact target tip?
    # A branch can be reachable from origin while still diverging from codex.
    try:
        _git(repo, ["merge-base", "--is-ancestor", baseline, head], cancelled)
        return True
    except BuildError as exc:
        cancelled_check(cancelled)
        if str(exc).startswith("Build operation failed (exit 1):"):
            return False
        raise


def resolve_builds(data_dir, candidate, log, cancelled, on_resolved):
    data_dir=Path(data_dir).resolve()
    data_dir.mkdir(mode=0o700,parents=True,exist_ok=True)
    if os.geteuid()==0:
        raise BuildError("Refusing to build as root")
    cache=data_dir/"build-cache"; cache.mkdir(mode=0o700,exist_ok=True)
    lock=data_dir/"build.lock"
    with lock.open("a") as f:
        while True:
            cancelled_check(cancelled)
            try:
                fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(.2)
        repo=data_dir/"storm.git"
        baseline,resolved=_resolve(repo,candidate,cancelled,log)
        includes_base=_includes_baseline(repo,baseline,resolved,cancelled)
        on_resolved(dict(includes_tested_baseline=includes_base,baseline={"sha":baseline},candidate={"sha":resolved},recipe=RECIPE))
        compiler=_process([COMPILER,"--version"],cancelled).splitlines()[0]
        dep=_dependency_digest()
        base,bm=_compile(repo,baseline,cache,compiler,dep,log,cancelled)
        cand,cm=_compile(repo,resolved,cache,compiler,dep,log,cancelled)
        return base,cand,dict(includes_tested_baseline=includes_base,baseline=bm,candidate=cm,recipe=RECIPE)
