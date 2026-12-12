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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["check", "push", "deploy"], default="check", nargs="?")
    args = parser.parse_args()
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
        remote = (f"set -eu; cd {ROOT}; test \"$(uname -m)\" = x86_64; "
                  "for repo in chapuu-backend chapuu-web-frontend; do "
                  "test \"$(git -C $repo branch --show-current)\" = master; "
                  "changes=$(git -C $repo status --porcelain --untracked-files=all); test -z \"$changes\"; done; "
                  "cert=deploy/traefik/letsencrypt/acme.json; "
                  "tracked=$(git -C chapuu-backend ls-files -- \"$cert\"); "
                  "test -z \"$tracked\" || { echo 'Reconcile tracked ACME state before release' >&2; exit 1; }; "
                  "sudo -n test -s \"chapuu-backend/$cert\"; "
                  "test \"$(stat -c %a chapuu-backend/$cert)\" = 600; "
                  "./pull.sh; "
                  f"test \"$(git -C chapuu-backend rev-parse HEAD)\" = {api}; "
                  f"test \"$(git -C chapuu-web-frontend rev-parse HEAD)\" = {web}")
        run(*ssh, remote, stdin=subprocess.DEVNULL)
        with archive.open("rb") as stream:
            run(*ssh, f"cd {ROOT}/chapuu-backend/deploy && bash activate.sh {api} {web} {digest}",
                stdin=stream)


if __name__ == "__main__":
    main()

