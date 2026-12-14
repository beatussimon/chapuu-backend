"""Run in local Ubuntu only, from a clean pair of master branches."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

BACK = Path(__file__).resolve().parents[1]
# Local directory and GitHub slug. The existing Lightsail checkout retains its old path.
WEB = BACK.parent / "chapuu-clients"
ROOT = "/home/ubuntu/chapuu"


def run(*args, cwd=BACK, **kwargs):
    subprocess.run(args, cwd=cwd, check=True, **kwargs)


def output(*args, cwd=BACK):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def revision(repo):
    if output("git", "branch", "--show-current", cwd=repo) != "master":
        raise SystemExit(f"Switch {repo.name} to master first")
    if output("git", "status", "--porcelain", "--untracked-files=all", cwd=repo):
        raise SystemExit(f"Uncommitted changes in {repo.name}")
    remote = output("git", "remote", "get-url", "--push", "origin", cwd=repo)
    if remote not in (f"git@github.com:beatussimon/{repo.name}.git",
                      f"https://github.com/beatussimon/{repo.name}.git"):
        raise SystemExit(f"Unexpected origin for {repo.name}")
    return output("git", "rev-parse", "HEAD", cwd=repo)


def publish(revs):
    for repo, sha in revs.items():
        if revision(repo) != sha:
            raise SystemExit("Checkout changed during verification")
        run("git", "push", "--dry-run", "origin", f"{sha}:refs/heads/master", cwd=repo)
    for repo, sha in revs.items():
        run("git", "push", "origin", f"{sha}:refs/heads/master", cwd=repo)
    for repo, sha in revs.items():
        tip = output("git", "ls-remote", "--exit-code", "origin", "refs/heads/master", cwd=repo)
        if tip.split()[0] != sha:
            raise SystemExit(f"Unexpected remote revision for {repo.name}")


def export_tree(repo, tree, context):
    context.mkdir()
    with tempfile.TemporaryFile() as archive:
        run("git", "archive", "--format=tar", tree, cwd=repo, stdout=archive)
        archive.seek(0)
        run("tar", "-xf", "-", cwd=context, stdin=archive)


def build(repo, sha, tag, scratch):
    context = scratch / repo.name
    export_tree(repo, sha, context)
    dockerfile = "Dockerfile.prod" if repo == BACK else "apps/web/Dockerfile.prod"
    run("docker", "build", "--platform=linux/amd64", "--label",
        f"org.opencontainers.image.revision={sha}", "-t", tag, "-f", dockerfile, ".", cwd=context)
    metadata = output("docker", "image", "inspect", "--format",
                      '{{.Os}}/{{.Architecture}} {{index .Config.Labels "org.opencontainers.image.revision"}}', tag)
    if metadata != f"linux/amd64 {sha}":
        raise SystemExit(f"Unexpected platform or revision for {tag}")


def pull_command(api, web, migrate_acme=False):
    """Only the reviewed legacy pair can enter the one-time bind mount transition."""
    before = f"set -eu; cd {ROOT}; test \"$(uname -m)\" = x86_64; " + r"""
cert=deploy/traefik/letsencrypt/acme.json
live=chapuu-backend/$cert
check_tree() {
    test "$(git -C "$1" branch --show-current)" = master
    changes=$(git -C "$1" status --porcelain --untracked-files=all)
    test "$changes" = "$2"
}
check_tree chapuu-web-frontend ""
"""
    if migrate_acme:
        before += r"""
original_mask=$(umask)
umask 077
exec 9>"$HOME/.chapuu-deploy.lock"
flock -n 9
test "$(git -C chapuu-backend rev-parse HEAD)" = 06bb31b3097e59bd9ff0e4cc45f56db5020b6dc9
test "$(git -C chapuu-web-frontend rev-parse HEAD)" = c6f3ad0d561ed4dbce2930d8aa1d669b3f9663ea
check_tree chapuu-backend " M $cert"
test "$(git -C chapuu-backend cat-file -s HEAD:$cert)" = 0
test -f "$live" && test ! -L "$live" || exit 1
test -s "$live"
dir=$(dirname "$live")
test "$(realpath "$dir")" = "$PWD/$dir"
test "$(ls -A "$dir")" = acme.json
test "$(stat -c %d "$dir")" = "$(stat -c %d "$HOME")"
mount=$(sudo -n docker inspect deploy-traefik-1 --format '{{range .Mounts}}{{if eq .Destination "/letsencrypt"}}{{.Type}}:{{.Source}}{{end}}{{end}}')
test "$mount" = "bind:$PWD/$dir"
set -- "$HOME"/chapuu-drift.*
test "$#" = 1
(cd "$1"; sha256sum --status -c SHA256SUMS)
cmp -s "$1/acme.json" "$live"
saved=$(mktemp -d "$HOME/chapuu-acme.XXXXXXXX")
install -m 600 "$live" "$saved/verified"
cmp -s "$saved/verified" "$live"
identity=$(stat -c '%d:%i:%u:%g' "$live")
chmod 600 "$live"
# A bind mount follows the original directory inode throughout the pull.
restore_live() {
    if test -d "$saved/runtime"; then
        if test -e "$dir"; then mv -T "$dir" "$saved/placeholder"; fi
        mv -T "$saved/runtime" "$dir"
    fi
}
trap restore_live EXIT
trap 'exit 1' HUP INT TERM
mv -T "$dir" "$saved/runtime"
umask "$original_mask"
git -C chapuu-backend restore --source=HEAD --worktree -- "$cert"
check_tree chapuu-backend ""
./pull.sh
restore_live
trap - EXIT HUP INT TERM
test "$(stat -c '%d:%i:%u:%g' "$live")" = "$identity"
cmp -s "$saved/verified" "$live"
git -C chapuu-backend check-ignore -q -- "$cert"
"""
    else:
        before += r"""
check_tree chapuu-backend ""
tracked=$(git -C chapuu-backend ls-files -- "$cert")
test -z "$tracked"
sudo -n test -s "$live"
test "$(stat -c %a "$live")" = 600
./pull.sh
"""
    return before + r"""
check_tree chapuu-backend ""
check_tree chapuu-web-frontend ""
tracked=$(git -C chapuu-backend ls-files -- "$cert")
test -z "$tracked"
sudo -n test -s "$live"
test "$(stat -c %a "$live")" = 600
""" + (f'test "$(git -C chapuu-backend rev-parse HEAD)" = {api}; '
       f'test "$(git -C chapuu-web-frontend rev-parse HEAD)" = {web}')


def workstation():
    if Path(ROOT).exists() or os.environ.get("SSH_CONNECTION"):
        raise SystemExit("Launch from the local workstation only")
    if not output("node", "--version").startswith("v22."):
        raise SystemExit("Select Node 22 in the local Ubuntu shell before releasing")
    if Path("/mnt/c").is_mount():
        if shutil.disk_usage("/mnt/c").free < 1536 * 1024**2:
            raise SystemExit("Free space on Windows C: is below the 1.5 GiB staging reserve")
        # The large npm install should not grow the Windows virtual disk.
        if "TMPDIR" not in os.environ and shutil.disk_usage("/dev/shm").free > 3 * 1024**3:
            os.environ["TMPDIR"] = "/dev/shm"
    os.environ.update(GIT_TERMINAL_PROMPT="0", GIT_SSH_COMMAND=(
        "ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=15"))


def production_ssh():
    host = os.environ.get("CHAPUU_HOST") or (BACK.parent / ".chapuu-host").read_text().strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]+", host):
        raise SystemExit("Set CHAPUU_HOST to the approved production host")
    return ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=15",
            "-o", "IdentitiesOnly=yes", "-i", str(Path.home()/".ssh/LightsailDefaultKey-ap-south-1-chapuu.pem"),
            "ubuntu@" + host]


def preflight(revs, ssh):
    for name in ("gpg", "openssl", "gpgconf", "gzip", "tar"):
        if not shutil.which(name):
            raise SystemExit(f"Missing local command: {name}")
    for repo, sha in revs.items():
        run("git", "push", "--dry-run", "origin", f"{sha}:refs/heads/master", cwd=repo)
    # Read-only counterpart of the activation checks. Recheck on the actual pull.
    remote = f"set -eu; cd {ROOT}; " + r"""
test -x pull.sh
test "$(uname -m)" = x86_64
test "$(df -Pk "$HOME" | awk 'NR==2 {print $4}')" -gt 4194304
test -s chapuu-backend/deploy/.env
cert=deploy/traefik/letsencrypt/acme.json
sudo -n test -s "chapuu-backend/$cert"
test "$(stat -c %a "chapuu-backend/$cert")" = 600
test -z "$(git -C chapuu-backend ls-files -- "$cert")"
for repo in chapuu-backend chapuu-web-frontend; do
    test "$(git -C "$repo" branch --show-current)" = master
    changes=$(git -C "$repo" status --porcelain --untracked-files=all)
    test -z "$changes"
    git -C "$repo" rev-parse HEAD
done
"""
    live = output(*ssh, remote).splitlines()
    if len(live) != len(revs) or any(not re.fullmatch("[a-f0-9]{40}", sha) for sha in live):
        raise SystemExit("Could not verify both live revisions")
    for (repo, sha), old in zip(revs.items(), live):
        run("git", "merge-base", "--is-ancestor", old, sha, cwd=repo)
        print(f"{repo.name} {old[:10]} -> {sha[:10]}", flush=True)
    print("Preflight passed. No source or services changed.", flush=True)


def check_web_image(image):
    # Exercise real unprivileged nginx workers, including directory traversal.
    # Reading files as root or running nginx -t alone cannot catch HTTP 403s.
    run("docker", "run", "--rm", "--network=none", "--entrypoint", "sh",
        image, "-ec", r"""
nginx -t
nginx
for name in logo.png favicon.png; do
    echo "Checking nginx /$name"
    wget -S -O /tmp/served "http://127.0.0.1/$name" 2>/tmp/headers || {
        grep 'HTTP/' /tmp/headers >&2 || true
        exit 1
    }
    grep -Eq 'HTTP/[0-9.]+ 200 ' /tmp/headers
    grep -Eiq 'Content-Type: image/png([[:space:]]|$)' /tmp/headers
    test -s /tmp/served
    cmp /tmp/served "/usr/share/nginx/html/$name"
    test "$(od -An -tx1 -N8 /tmp/served | tr -d '[:space:]')" = 89504e470d0a1a0a
    test "$(tail -c 12 /tmp/served | od -An -tx1 | tr -d '[:space:]')" = 0000000049454e44ae426082
done
echo "Public PNG checks passed"
""")


def web_tests(root):
    tests = sorted(str(path.relative_to(root)) for path in (root / "src").rglob("*.test.*")
                   if path.suffix in {".js", ".mjs", ".cjs"})
    if not tests:
        raise SystemExit("No web tests discovered")
    run("node", "--test", *tests, cwd=root)


def main():
    parser = argparse.ArgumentParser(description="Local Ubuntu release driver. Read deploy/README.md before publishing.")
    parser.add_argument("action", choices=["doctor", "check", "capacity", "push", "deploy", "ship"], default="check", nargs="?")
    parser.add_argument("--migrate-acme", action="store_true",
                        help="Legacy bind mount only, after verified off-host recovery and drift review")
    args = parser.parse_args()
    if args.migrate_acme and args.action != "deploy":
        parser.error("--migrate-acme requires deploy")
    workstation()
    if args.action in ("doctor", "deploy", "ship"):
        if subprocess.run(["ssh-add", "-l"], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode:
            raise SystemExit("Deployment requires an SSH agent with a loaded identity")
    revs = {repo: revision(repo) for repo in (BACK, WEB)}
    api, web = revs.values()
    images = [f"chapuu-backend:{api}", f"chapuu-web:{web}"]
    docker_host = os.environ.get("DOCKER_HOST") or output(
        "docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if os.environ.get("DOCKER_CONTEXT"):
        docker_host = output("docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if not docker_host.startswith("unix://"):
        raise SystemExit("A local Unix Docker socket is required")
    if os.environ.get("BUILDKIT_HOST") or os.environ.get("BUILDX_BUILDER"):
        raise SystemExit("Clear custom builders and run with local Docker")
    run("docker", "info", "--format", "{{.OSType}}")
    if args.action in ("doctor", "deploy", "ship"):
        ssh = production_ssh()
        if not args.migrate_acme:
            preflight(revs, ssh)
        if args.action == "doctor":
            return
    if args.action in ("capacity", "ship"):
        run("node", "-e", "require('playwright')", cwd=WEB)
    run("python3", "-m", "unittest", "deploy.test_release")
    for script in ("activate.sh", "backup-verify.sh", "capacity.sh"):
        run("bash", "-n", "deploy/" + script)
    # Never replace the developer's working node_modules or read local .env files.
    with tempfile.TemporaryDirectory(prefix="chapuu-verify-") as tmp:
        verify = Path(tmp) / "frontend"
        export_tree(WEB, web, verify)
        run("npm", "ci", "--no-fund", "--no-audit", cwd=verify)
        run("npm", "run", "build", "--", "--force", "--concurrency=1", cwd=verify)
        web_tests(verify / "apps/web")
    with tempfile.TemporaryDirectory(prefix="chapuu-release-") as tmp:
        scratch = Path(tmp)
        for (repo, sha), tag in zip(revs.items(), images):
            build(repo, sha, tag, scratch)
        check_web_image(images[1])
        for cmd in (["makemigrations", "--check", "--dry-run"], ["test", "--noinput"]):
            run("docker", "run", "--rm", "--network=none", "--entrypoint", "python",
                images[0], "manage.py", *cmd)
        if args.action == "check":
            return
        if args.action in ("capacity", "ship"):
            run("bash", "deploy/capacity.sh", images[0])
            if args.action == "capacity":
                return
            preflight(revs, ssh)
        if args.action in ("deploy", "ship") and not args.migrate_acme:
            print("Verifying off-host recovery before publishing", flush=True)
            run("bash", "deploy/backup-verify.sh", images[0])
        publish(revs)
        if args.action == "push":
            return
        archive = scratch / "images.tar.gz"
        with archive.open("wb") as out:
            with subprocess.Popen(["docker", "save", *images], stdout=subprocess.PIPE) as save:
                run("gzip", "-1", stdin=save.stdout, stdout=out)
                if save.wait():
                    raise SystemExit("Docker image export failed")
        with archive.open("rb") as stream:
            checksum = sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                checksum.update(chunk)
            digest = checksum.hexdigest()
        # No shell scripts or source travel over stdin. The receiver comes from GitHub.
        remote = pull_command(api, web, args.migrate_acme)
        run(*ssh, remote, stdin=subprocess.DEVNULL)
        with archive.open("rb") as stream:
            run(*ssh, f"cd {ROOT}/chapuu-backend/deploy && bash activate.sh {api} {web} {digest}",
                stdin=stream)
        run("python3", "deploy/smoke.py")
        print(f"Activated and verified {api} {web}")


if __name__ == "__main__":
    main()

