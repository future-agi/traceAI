"""Release notes list a release's commits when its package has no changelog section. All offline: fake gh."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).parent))
import github_release
import release_notes


class PreviousTagTests(unittest.TestCase):
    def test_picks_the_highest_lower_version_of_the_same_package(self):
        tags = ['traceai-openai-v0.1.9', 'traceai-openai-v0.1.10', 'traceai-openai-v0.2.0', 'traceai-openai-v0.1.2']
        self.assertEqual(github_release.previous_tag(tags, 'traceai-openai-v0.2.0', '0.2.0'), 'traceai-openai-v0.1.10')

    def test_ignores_other_packages_and_non_release_versions(self):
        tags = ['traceai-openai-agents-v0.1.5', 'traceai-openai-v0.1.0-rc.1', 'traceai-openai-vnext', 'go/openai/v0.1.4']
        self.assertIsNone(github_release.previous_tag(tags, 'traceai-openai-v0.2.0', '0.2.0'))

    def test_go_module_tags(self):
        tags = ['go/openai/v0.1.4', 'go/openai/v0.1.5', 'go/bedrock/v0.1.9']
        self.assertEqual(github_release.previous_tag(tags, 'go/openai/v0.1.6', '0.1.6'), 'go/openai/v0.1.5')

    def test_a_first_release_has_none(self):
        self.assertIsNone(github_release.previous_tag([], 'a-v0.1.0', '0.1.0'))
        self.assertIsNone(github_release.previous_tag(['a-v0.1.0'], 'a-v0.1.0', '0.1.0'))


class NotesTests(unittest.TestCase):
    def test_changelog_section_wins_over_commits(self):
        text = '# Changelog\n\n## [1.2.0]\n\n- from the changelog\n'
        body = release_notes.notes('a', '1.2.0', changelog_text=text, install='pip install a', commits=['x'], since='a-v1.1.0')
        self.assertIn('from the changelog', body)
        self.assertNotIn('Changes since', body)

    def test_commits_listed_when_no_section(self):
        body = release_notes.notes('a', '1.2.0', changelog_text=None, install='pip install a',
                                   commits=['fix: one', 'feat: two'], since='a-v1.1.0')
        self.assertTrue(body.startswith('Changes since `a-v1.1.0`:\n\n- fix: one\n- feat: two'))
        self.assertTrue(body.endswith('**Install:** `pip install a`\n'))

    def test_long_lists_are_cut(self):
        body = release_notes.notes('a', '1.2.0', changelog_text=None, install='i',
                                   commits=[f'c{i}' for i in range(release_notes.MAX_COMMITS + 3)], since='a-v1.1.0')
        self.assertEqual(body.count('\n- c'), release_notes.MAX_COMMITS)
        self.assertIn('- … and 3 more', body)

    def test_no_commits_since_the_previous_tag(self):
        body = release_notes.notes('a', '1.2.0', changelog_text=None, install='i', commits=[], since='a-v1.1.0')
        self.assertIn('No commits to this package since `a-v1.1.0`', body)

    def test_unknown_commits_keep_the_old_pointer(self):
        body = release_notes.notes('a', '1.2.0', changelog_text=None, install='i')
        self.assertIn('see the commits since the previous tag', body)

    def test_handles_in_subjects_do_not_notify(self):
        body = release_notes.notes('a', '1.2.0', changelog_text=None, install='i', since='a-v1.1.0', commits=[
            'fix: thanks @some-user for the report',
            'docs: write to team@example.com',
            'chore: keep `@pinned` as written',
        ])
        self.assertIn('- fix: thanks `@some-user` for the report', body)
        self.assertNotIn(' @some-user', body)
        self.assertIn('- docs: write to team@example.com', body)
        self.assertIn('- chore: keep `@pinned` as written', body)
        self.assertNotIn('``@pinned``', body)


class ReleaseCommitsTests(unittest.TestCase):
    def _gh(self, compare_pages, path_pages=None, status='ahead', total_commits=None):
        import json as _json
        path_pages = path_pages or []
        if total_commits is None:
            total_commits = sum(len(p) for p in compare_pages)

        def gh(*args):
            target = args[0] if args[0] != '--paginate' else args[1]
            if '/git/matching-refs/tags/' in target:
                return 'refs/tags/a-v1.0.0\nrefs/tags/a-v1.1.0\nrefs/tags/a-v1.2.0\n'
            if '/compare/' in target:
                page = int(target.rsplit('page=', 1)[1])
                commits = compare_pages[page - 1] if page <= len(compare_pages) else []
                return _json.dumps({'status': status, 'total_commits': total_commits, 'commits': commits})
            if '/commits?' in target:
                page = int(target.rsplit('page=', 1)[1])
                return path_pages[page - 1] if page <= len(path_pages) else ''
            raise AssertionError(f'unexpected gh api target: {target}')
        return gh

    def test_includes_commit_dated_before_previous_tag_but_merged_after(self):
        # Previous tag a-v1.1.0 is at 2026-12-01T00:00:00Z; commit c1 was committed earlier
        # (2026-11-28) on a branch and merged after a-v1.1.0, so compare includes it.
        compare = [[
            ['c1', '2026-11-28T00:00:00Z', 'fix: committed before tag, merged after'],
            ['c2', '2026-12-03T00:00:00Z', 'feat: newest'],
        ]]
        path_page = 'c2\nc0-outside-range\nc1\n'
        with patch.object(github_release, '_gh_api', side_effect=self._gh(compare, [path_page])) as gh:
            since, commits = github_release.release_commits('o/r', 'a-v1.2.0', '1.2.0', 'f' * 40, 'python/frameworks/a')
        self.assertEqual(since, 'a-v1.1.0')
        self.assertEqual(commits, ['feat: newest', 'fix: committed before tag, merged after'])
        self.assertIn('/compare/a-v1.1.0...', gh.call_args_list[1].args[0])
        self.assertIn('&path=python/frameworks/a', gh.call_args_list[2].args[0])
        self.assertIn('&since=2026-11-27T23:59:59Z', gh.call_args_list[2].args[0])

    def test_pathless_uses_compare_range_newest_first(self):
        compare = [[
            ['c1', '2026-11-25T00:00:00Z', 'fix: older branch commit'],
            ['c2', '2026-12-03T00:00:00Z', 'feat: newest'],
        ]]
        with patch.object(github_release, '_gh_api', side_effect=self._gh(compare)) as gh:
            since, commits = github_release.release_commits('o/r', 'a-v1.2.0', '1.2.0', 'f' * 40, None)
        self.assertEqual((since, commits), ('a-v1.1.0', ['feat: newest', 'fix: older branch commit']))
        self.assertEqual(gh.call_count, 2)

    def test_truncated_compare_gives_nothing(self):
        compare = [[['c1', '2026-12-03T00:00:00Z', 'feat: x']]]
        with patch.object(github_release, '_gh_api', side_effect=self._gh(compare, total_commits=300)):
            self.assertEqual(github_release.release_commits('o/r', 'a-v1.2.0', '1.2.0', 'f' * 40, None), (None, None))

    def test_range_that_the_pages_cannot_hold_costs_one_compare_request(self):
        compare = [[[f'c{p}-{i}', '2026-12-03T00:00:00Z', 'feat: x'] for i in range(100)]
                   for p in range(github_release.COMMIT_PAGES + 1)]
        with patch.object(github_release, '_gh_api', side_effect=self._gh(compare)) as gh:
            self.assertEqual(github_release.release_commits('o/r', 'a-v1.2.0', '1.2.0', 'f' * 40, None), (None, None))
        self.assertEqual(gh.call_count, 2)

    def test_range_that_just_fits_the_pages_is_listed(self):
        compare = [[[f'c{p}-{i}', '2026-12-03T00:00:00Z', f'feat: {p}-{i}'] for i in range(100)]
                   for p in range(github_release.COMMIT_PAGES)]
        with patch.object(github_release, '_gh_api', side_effect=self._gh(compare)) as gh:
            since, commits = github_release.release_commits('o/r', 'a-v1.2.0', '1.2.0', 'f' * 40, None)
        self.assertEqual((since, len(commits)), ('a-v1.1.0', 500))
        self.assertEqual((commits[0], commits[-1]), ('feat: 4-99', 'feat: 0-0'))
        self.assertEqual(gh.call_count, 1 + github_release.COMMIT_PAGES)

    def test_diverged_or_behind_compare_gives_nothing(self):
        with patch.object(github_release, '_gh_api', side_effect=self._gh([[]], status='diverged', total_commits=1)):
            self.assertEqual(github_release.release_commits('o/r', 'a-v1.2.0', '1.2.0', 'f' * 40, None), (None, None))

    def test_identical_compare_returns_empty_list(self):
        with patch.object(github_release, '_gh_api', side_effect=self._gh([[]], status='identical', total_commits=0)):
            self.assertEqual(github_release.release_commits('o/r', 'a-v1.2.0', '1.2.0', 'f' * 40, 'python/frameworks/a'), ('a-v1.1.0', []))

    def test_path_pages_exhausted_gives_nothing(self):
        compare = [[['c1', '2026-12-03T00:00:00Z', 'feat: x']]]
        full_page = '\n'.join(f'sha{i}' for i in range(100)) + '\n'
        with patch.object(github_release, '_gh_api', side_effect=self._gh(compare, [full_page] * github_release.COMMIT_PAGES)):
            self.assertEqual(github_release.release_commits('o/r', 'a-v1.2.0', '1.2.0', 'f' * 40, 'python/frameworks/a'), (None, None))


class CreateReleaseTests(unittest.TestCase):
    CREATE = ['gh', 'release', 'create', 'a-v1.2.0']

    def _run(self, *answers):
        """Each answer is (command, returncode, text); the commands must come in this order."""
        calls = []

        def run(command, **kwargs):
            word, code, text = answers[len(calls)]
            calls.append(command)
            self.assertEqual(command[2], word)
            return Mock(returncode=code, stdout=text, stderr=text)
        with patch('subprocess.run', side_effect=run), patch.object(github_release.time, 'sleep') as sleep, \
             patch('sys.stderr'), patch('sys.stdout'):
            try:
                github_release.create_release('a-v1.2.0', self.CREATE)
            finally:
                self.assertEqual(len(calls), len(answers))
                self.pauses = [c.args[0] for c in sleep.call_args_list]

    def test_server_error_is_tried_again_after_a_pause(self):
        self._run(('create', 1, 'HTTP 500 (https://api.github.com/repos/o/r/releases/1)'), ('view', 1, 'release not found'),
                  ('create', 0, ''))
        self.assertEqual(self.pauses, [github_release.CREATE_PAUSE])

    def test_release_that_is_public_after_an_error_is_done(self):
        self._run(('create', 1, 'HTTP 502'), ('view', 0, 'false\n'))

    def test_draft_left_by_an_error_is_removed_first(self):
        self._run(('create', 1, 'HTTP 500'), ('view', 0, 'true\n'), ('delete', 0, ''), ('create', 0, ''))

    def test_broken_connection_is_tried_again(self):
        for words in ('Post "https://api.github.com/repos/o/r/releases": EOF', 'unexpected EOF',
                      'dial tcp 127.0.0.1:443: connect: connection refused', 'read: connection reset by peer',
                      'net/http: TLS handshake timeout', 'error connecting to api.github.com'):
            with self.subTest(words=words):
                self._run(('create', 1, words), ('view', 1, 'release not found'), ('create', 0, ''))

    def test_refusal_is_not_tried_again(self):
        with self.assertRaises(SystemExit):
            self._run(('create', 1, 'HTTP 403: Resource not accessible by integration'), ('view', 1, ''))
        self.assertEqual(self.pauses, [])

    def test_already_there_counts_as_done(self):
        self._run(('create', 1, 'HTTP 422: Validation Failed\nRelease.tag_name already exists'), ('view', 0, 'false\n'))

    def test_gives_up_after_the_last_attempt(self):
        again = (('create', 1, 'HTTP 503'), ('view', 1, ''))
        with self.assertRaises(SystemExit):
            self._run(*again * github_release.CREATE_ATTEMPTS)
        self.assertEqual(len(self.pauses), github_release.CREATE_ATTEMPTS - 1)


class MainTests(unittest.TestCase):
    def _main(self, *answers):
        """The gh commands of main() when gh gives these answers, one after the other."""
        with tempfile.TemporaryDirectory() as d:
            env = {'TAG': 'a-v1.2.0', 'NAME': 'a', 'VERSION': '1.2.0', 'RUNNER_TEMP': d, 'GITHUB_SHA': 'f' * 40}
            with patch.dict(os.environ, env), patch.object(sys, 'argv', ['script', '--install', 'pip install a']), \
                 patch.object(github_release, 'release_commits', return_value=(None, None)), patch('sys.stdout'), \
                 patch('subprocess.run', side_effect=answers) as run:
                try:
                    github_release.main()
                finally:
                    self.calls = run.call_args_list
                    self.assertEqual(len(self.calls), len(answers))
        return [c.args[0][1:4] for c in self.calls]

    def test_draft_of_a_stopped_run_is_replaced(self):
        commands = self._main(Mock(returncode=0, stdout='true\n'), Mock(returncode=0), Mock(returncode=0))
        self.assertEqual(commands, [['release', word, 'a-v1.2.0'] for word in ('view', 'delete', 'create')])
        self.assertNotIn('--cleanup-tag', self.calls[1].args[0], 'the tag stays')

    def test_draft_that_cannot_be_removed_stops_the_release(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self._main(Mock(returncode=0, stdout='true\n'), subprocess.CalledProcessError(1, 'gh'))
        self.assertTrue(self.calls[1].kwargs['check'])

    def test_public_release_is_left_alone(self):
        self.assertEqual(self._main(Mock(returncode=0, stdout='false\n')), [['release', 'view', 'a-v1.2.0']])

    def _run(self, release_commits):
        with tempfile.TemporaryDirectory() as d:
            env = {'TAG': 'a-v1.2.0', 'NAME': 'a', 'VERSION': '1.2.0', 'RUNNER_TEMP': d, 'GITHUB_SHA': 'f' * 40,
                   'GITHUB_REPOSITORY': 'o/r', 'CHANGELOG': 'python/frameworks/a/CHANGELOG.md'}
            with patch.dict(os.environ, env), patch.object(sys, 'argv', ['script', '--install', 'pip install a']), \
                 patch.object(github_release, 'release_commits', release_commits), \
                 patch('subprocess.run', side_effect=[Mock(returncode=1), Mock(returncode=0)]) as run:
                github_release.main()
                self.assertEqual(run.call_count, 2)
                return (Path(d) / 'release-notes.md').read_text()

    def test_notes_list_the_commits(self):
        lookup = Mock(return_value=('a-v1.1.0', ['feat: newest']))
        body = self._run(lookup)
        self.assertIn('- feat: newest', body)
        self.assertEqual(lookup.call_args.args[4], 'python/frameworks/a')

    def test_a_failed_lookup_does_not_stop_the_release(self):
        body = self._run(Mock(side_effect=RuntimeError('network')))
        self.assertIn('see the commits since the previous tag', body)


if __name__ == '__main__':
    unittest.main()
