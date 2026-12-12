"""Run in local Ubuntu only, from a clean pair of master branches."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import re
import subprocess
import tempfile

BACK = Path(__file__).resolve().parents[1]
WEB = BACK.parent / "chapuu-web-frontend"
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
    export_tree(repo, sha if repo == BACK else sha + ":apps/web", context)
    run("docker", "build", "--platform=linux/amd64", "--label",
        f"org.opencontainers.image.revision={sha}", "-t", tag, "-f", "Dockerfile.prod", ".", cwd=context)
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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["check", "push", "deploy"], default="check", nargs="?")
    parser.add_argument("--migrate-acme", action="store_true",
                        help="Legacy bind mount only, after verified off-host recovery and drift review")
    args = parser.parse_args()
    if args.migrate_acme and args.action != "deploy":
        parser.error("--migrate-acme requires deploy")
    if Path(ROOT).exists() or os.environ.get("SSH_CONNECTION"):
        raise SystemExit("Launch from the local workstation only")
    if args.action == "deploy":
        # Check before building or publishing either revision.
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
    # Never replace the developer's working node_modules or read local .env files.
    with tempfile.TemporaryDirectory(prefix="chapuu-verify-") as tmp:
        verify = Path(tmp) / "frontend"
        export_tree(WEB, web, verify)
        run("npm", "ci", "--no-fund", "--no-audit", cwd=verify)
        run("npm", "run", "build", "--", "--force", "--concurrency=1", cwd=verify)
        run("node", "--test", "src/pages/tvBoard.test.mjs", "src/utils/productOptions.test.js",
            cwd=verify / "apps/web")
    with tempfile.TemporaryDirectory(prefix="chapuu-release-") as tmp:
        scratch = Path(tmp)
        for (repo, sha), tag in zip(revs.items(), images):
            build(repo, sha, tag, scratch)
        for cmd in (["makemigrations", "--check", "--dry-run"], ["test", "--noinput"]):
            run("docker", "run", "--rm", "--network=none", "--entrypoint", "python",
                images[0], "manage.py", *cmd)
        run("docker", "run", "--rm", "--network=none", images[1], "nginx", "-t")
        if args.action == "check":
            return
        publish(revs)
        if args.action == "push":
            return
        host = os.environ.get("CHAPUU_HOST", "")
        if not host:
            host = (BACK.parent / ".chapuu-host").read_text().strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]+", host):
            raise SystemExit("Set CHAPUU_HOST to the approved production host")
        ssh = ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=15",
               "-o", "IdentitiesOnly=yes", "-i", str(Path.home()/".ssh/LightsailDefaultKey-ap-south-1-chapuu.pem"),
               "ubuntu@" + host]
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


if __name__ == "__main__":
    main()

