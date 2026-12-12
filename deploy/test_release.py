"""Rehearse a legacy fast-forward without a server or real certificates."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from deploy import release


class PullTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.api = self.root / 'chapuu-backend'
        self.web = self.root / 'chapuu-web-frontend'
        self.live = self.api / 'deploy/traefik/letsencrypt/acme.json'
        self.live.parent.mkdir(parents=True)
        self.live.touch()
        self.web.mkdir()
        (self.live.parents[1] / 'dynamic.yml').touch()
        self.tips = []
        for repo in (self.api, self.web):
            self.git(repo, 'init', '-q', '-b', 'master')
            self.git(repo, 'add', '.')
            self.git(repo, 'commit', '-qm', 'baseline', '--allow-empty')
            self.tips.append(self.git(repo, 'rev-parse', 'HEAD'))
        self.git(self.api, 'switch', '-qc', 'release')
        self.live.unlink()
        (self.api / '.gitignore').write_text('**/letsencrypt/\n')
        self.git(self.api, 'add', '-A')
        self.git(self.api, 'commit', '-qm', 'external storage')
        self.target = self.git(self.api, 'rev-parse', 'HEAD')
        self.git(self.api, 'switch', '-q', 'master')
        self.live.write_text('synthetic runtime')
        self.inode = self.live.stat().st_ino
        backup = self.root / 'chapuu-drift.fixture'
        backup.mkdir()
        (backup / 'acme.json').write_bytes(self.live.read_bytes())
        with (backup / 'SHA256SUMS').open('w') as output:
            subprocess.run(['sha256sum', 'acme.json'], cwd=backup, stdout=output, check=True)
        self.launcher = self.root / 'pull.sh'
        self.launcher.write_text('#!/bin/sh\ngit -C chapuu-backend merge -q --ff-only release\n')
        self.launcher.chmod(0o700)

    def git(self, repo, *args):
        return subprocess.check_output(
            ['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
             '-c', 'commit.gpgsign=false', *args], cwd=repo, text=True).strip()

    def pull(self, migrate=True):
        cmd = release.pull_command(self.target, self.tips[1], migrate)
        cmd = cmd.replace(release.ROOT, str(self.root))
        cmd = cmd.replace('06bb31b3097e59bd9ff0e4cc45f56db5020b6dc9', self.tips[0])
        cmd = cmd.replace('c6f3ad0d561ed4dbce2930d8aa1d669b3f9663ea', self.tips[1])
        stub = '''sudo() {
            shift
            case "$1" in
                docker) echo "bind:$PWD/$dir" ;;
                test) "$@" ;;
                *) return 1 ;;
            esac
        }
        '''
        return subprocess.run(['bash', '-c', stub + cmd], env=dict(os.environ, HOME=str(self.root))).returncode

    def verify_live(self):
        self.assertEqual(self.live.stat().st_ino, self.inode)
        self.assertEqual(self.live.read_text(), 'synthetic runtime')
        self.assertEqual(self.live.stat().st_mode & 0o777, 0o600)

    def test_transition_then_ordinary_pull(self):
        self.assertNotEqual(self.pull(False), 0)
        self.assertEqual(self.pull(), 0)
        self.verify_live()
        self.assertNotEqual(self.pull(), 0)
        self.assertEqual(self.pull(False), 0)
        self.verify_live()

    def test_failed_pull_restores_original_inode(self):
        self.launcher.write_text('#!/bin/sh\nexit 9\n')
        self.assertEqual(self.pull(), 9)
        self.verify_live()
        self.assertEqual(self.git(self.api, 'rev-parse', 'HEAD'), self.tips[0])

    def test_backup_mismatch_stops_before_pull(self):
        (self.root / 'chapuu-drift.fixture/acme.json').write_text('different')
        self.assertNotEqual(self.pull(), 0)
        self.assertEqual(self.git(self.api, 'rev-parse', 'HEAD'), self.tips[0])
        self.assertEqual(self.live.stat().st_ino, self.inode)

    def test_unexpected_drift_stops_before_pull(self):
        (self.web / 'unexpected').touch()
        self.assertNotEqual(self.pull(), 0)
        self.assertEqual(self.git(self.api, 'rev-parse', 'HEAD'), self.tips[0])
