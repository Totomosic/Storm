# Deployment on Oracle Linux / ARM64

Run one dedicated nonroot worker user and one serial build/match job, apart
from the live Arena and game server. The build never uses their trees and
never calls upstream scripts/Makefiles. It builds published commits of the
fixed public Totomosic/Storm repository using GNU C++17 and -O2. Historical
commits from before the current classical source layout may fail cleanly.

1. Verify the release archive's SHA256 through the trusted delivery channel.
2. Check VM resource headroom. Install python3 (3.9+), git, gcc-c++,
   bubblewrap, libseccomp using your approved OS package manager. The
   vendored python-chess and the exact pinned spdlog headers are included;
   no pip dependency install or engine-supplied submodule checkout is needed.
3. Verify unprivileged bubblewrap and user namespaces are permitted. If they
   aren't, do not bypass the sandbox; configure the required kernel/SELinux
   policy or use a separate isolated worker host.
4. Unpack, review deploy/install.sh, then sudo bash deploy/install.sh.
   This provisions only /opt/storm-lab, /var/lib/storm-lab, /etc/storm-lab,
   the dedicated service account and unit. It enables the systemd service,
   binds localhost:8788, installs the agent CLI at /opt/storm-lab/tools/stormlab.py, and creates a private API bearer credential on first
   installation (or retains the existing one).
5. Inspect sudo systemctl status storm-lab and sudo journalctl -u storm-lab.
   Read the credential only when necessary via sudo cat /etc/storm-lab/token.
   Keep it out of shell history, URLs, and public messages.
6. For access over Tailscale, forward 8788 through an authorized SSH
   connection, or use a verified HTTPS reverse proxy. If adding a subpath to
   an existing TLS nginx site, merge only deploy/nginx-example.conf inside
   the existing server block, test nginx -t, and reload; the example is not a
   standalone site config. Do not open the build port to the public internet.

Limits favor the game server: nice 10, CPUWeight 20, one active job,
MemoryMax 1.3GiB, TasksMax 45, no CPU hard quota to preserve move-time
interpretability. On a contended single-core VM, time-based match results
are noisy. Prefer idle periods; fixed-node benchmark is complementary.
Configuration overrides are in /etc/storm-lab/environment; restrict ownership
to root and permissions 0640 or tighter. No client-side option changes the
trusted repository or runs arbitrary commands.

The build cache is bounded: at most 24 immutable commit/compiler/dependency
artifacts (and ~1GiB total binary bytes). Keep referenced builds if you want
to reproduce old jobs; only the administrator should remove unreferenced
cache entries after stopping the service. Back up /var/lib/storm-lab while the
service is stopped. Never delete active job data. Root owns the app; only the
lab service may write its DB/artifacts. Do not run a service job as root.
Commits must be trusted reviewed published source; the sandbox is defense
in depth, not a promise against kernel escape.

## GitHub PR comment credential

Commit mode needs only the existing private Lab API bearer at
`/etc/storm-lab/token`. PR mode also needs a GitHub credential, owned by the
GitHub account that should post the comments. In GitHub's fine-grained
personal access token settings, select **only** the `Totomosic/Storm`
repository, grant **Pull requests: Read and write** (with the automatically
required read-only Metadata permission), and set a suitable expiry. Do not
grant Contents write, administration, merge or broader repository access.
The token itself is never passed to the browser, CLI, build, or engine.

Install or rotate the credential as an administrator, using a private
terminal and editor, never by pasting it into chat, a command argument,
a shell command, a URL or a log. One safe procedure is:

```sh
# Wait for active PR jobs/comment delivery to settle before rotating.
sudo install -o root -g root -m 0600 /dev/null /etc/storm-lab/github-token.new
sudoedit /etc/storm-lab/github-token.new
# Enter only the new token in the editor, save, and close.
sudo chown root:storm-lab /etc/storm-lab/github-token.new
sudo chmod 0440 /etc/storm-lab/github-token.new
sudo mv -fT /etc/storm-lab/github-token.new /etc/storm-lab/github-token
sudo stat -c '%U:%G %a' /etc/storm-lab/github-token
```

Expected ownership/mode: `root:storm-lab 440`. The GitHub client reads the
token from this fixed file as needed, so a routine atomic rotation does
not require restarting the worker. If a restart is necessary for another
reason, let active jobs finish first; interrupted runs retain partial
results. In the dashboard or using `stormlab.py pulls`, verify PR discovery
and that `comments_configured` is true; this confirms configuration, not
effective write permission. Successful comment delivery is recorded by
the next explicitly authorized PR experiment. Do not post a test comment
without authorization. Revoke the superseded token in GitHub after the
replacement is verified. If the token is absent or invalid, commit mode
remains available; explicit PR submission cannot proceed without a
configured/verified commenting identity.

PR mode is opt-in for each run. Its start and final comments are visible
on the public PR and contain requested/resolved commits, run configuration,
job identity, status and structured numerical evidence. The service
attempts one comment for each phase with bounded retries and tracks
delivery state, comment IDs and errors. It does not auto-merge PRs or post
private logs or credentials. Only the fixed public repository is supported,
and fork PRs or PRs targeting another base branch cannot trigger builds.
