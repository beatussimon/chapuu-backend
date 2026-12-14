"""Rehearse a legacy fast-forward without a server or real certificates."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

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
        policy = self.live.parents[1] / 'policies' / 'dynamic.yml'
        policy.parent.mkdir()
        policy.touch()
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


class ReleaseWorkflowTest(unittest.TestCase):
    def test_web_build_keeps_shared_workspace_in_commit_context(self):
        sha = 'f' * 40
        scratch = Path('/tmp/release-fixture')
        with mock.patch.object(release, 'export_tree') as export, \
                mock.patch.object(release, 'run') as run, \
                mock.patch.object(release, 'output', return_value='linux/amd64 ' + sha):
            release.build(release.WEB, sha, 'test-web', scratch)
        export.assert_called_once_with(release.WEB, sha, scratch / release.WEB.name)
        self.assertEqual(run.call_args.args[-3:], ('-f', 'apps/web/Dockerfile.prod', '.'))

    def test_discovers_all_web_suites(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            src = root / 'src' / 'nested'
            src.mkdir(parents=True)
            with mock.patch.object(release, 'run') as run:
                with self.assertRaises(SystemExit):
                    release.web_tests(root)
                for f in ('a.test.js', 'b.test.mjs', 'other.js'):
                    (src / f).touch()
                release.web_tests(root)
                run.assert_called_once_with('node', '--test', 'src/nested/a.test.js',
                                            'src/nested/b.test.mjs', cwd=root)

    def exercise(self, stop):
        events = []

        def gate(key):
            events.append(key)
            if key == stop:
                raise RuntimeError('simulated failure')

        def run(*args, **kwargs):
            if args[0] == 'bash' and args[1] != '-n':
                gate(args[1])

        # No real GitHub, server, Docker engine or production database.
        with mock.patch.dict(os.environ, {'DOCKER_HOST': 'unix:///var/run/docker.sock'}, clear=True), \
                mock.patch('sys.argv', ['release.py', 'ship']), \
                mock.patch.object(release, 'workstation'), \
                mock.patch.object(release.subprocess, 'run', return_value=mock.Mock(returncode=0)), \
                mock.patch.object(release, 'revision', return_value='a' * 40), \
                mock.patch.object(release, 'production_ssh', return_value=['ssh']), \
                mock.patch.object(release, 'preflight', side_effect=lambda *_: gate('doctor')), \
                mock.patch.object(release, 'run', side_effect=run), \
                mock.patch.object(release, 'build'), mock.patch.object(release, 'export_tree'), \
                mock.patch.object(release, 'check_web_image', side_effect=lambda *_: gate('web-assets')), \
                mock.patch.object(release, 'web_tests'), \
                mock.patch.object(release, 'publish', side_effect=lambda *_: gate('publish')):
            with self.assertRaisesRegex(RuntimeError, 'simulated failure'):
                release.main()
        return events

    def test_unservable_web_assets_stop_release_before_publish(self):
        self.assertEqual(self.exercise('web-assets'), ['doctor', 'web-assets'])

    def test_failed_capacity_prevents_backup_and_publish(self):
        self.assertEqual(self.exercise('deploy/capacity.sh'), ['doctor', 'web-assets', 'deploy/capacity.sh'])

    def test_failed_restore_prevents_publish(self):
        self.assertEqual(self.exercise('deploy/backup-verify.sh'),
                         ['doctor', 'web-assets', 'deploy/capacity.sh', 'doctor', 'deploy/backup-verify.sh'])

    def test_publish_follows_verified_restore(self):
        self.assertEqual(self.exercise('publish'),
                         ['doctor', 'web-assets', 'deploy/capacity.sh', 'doctor', 'deploy/backup-verify.sh', 'publish'])
