import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tangentswarm import localtests


class LocalTestsModeTest(unittest.TestCase):
    def test_defaults_to_github_and_scopes_to_platform(self):
        with tempfile.TemporaryDirectory() as td:
            mf = Path(td) / 'test-mode'
            with mock.patch.dict(os.environ, {}, clear=False), \
                 mock.patch.object(localtests, 'MODE_FILE', mf):
                os.environ.pop(localtests.MODE_ENV, None)
                self.assertEqual(localtests.mode('tangentcode/platform'), 'github')
                self.assertFalse(localtests.is_local('tangentcode/platform'))
                mf.write_text('local\n')
                self.assertEqual(localtests.mode('tangentcode/platform'), 'local')
                self.assertTrue(localtests.is_local('tangentcode/platform'))
                # Other boards never use local mode
                self.assertEqual(localtests.mode('tangentcode/tangentswarm'), 'github')
                self.assertFalse(localtests.is_local('tangentcode/tangentswarm'))
                # Env var overrides file
                with mock.patch.dict(os.environ, {localtests.MODE_ENV: 'github'}):
                    self.assertEqual(localtests.mode('tangentcode/platform'), 'github')

    def test_gate_rows_marks_row5_pass_when_local_green(self):
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            head = 'deadbeef' * 5
            localtests.write_state(head, {
                'repo': 'tangentcode/platform',
                'pr': 1081,
                'head': head,
                'status': 'pass',
                'duration_s': 42.5,
                'groups': [{'name': 'vitest', 'status': 'pass'}],
            }, sd)
            rows = [
                ('1 Not draft', True, 'ok'),
                ('5 CI green (Linux)', False, 'missing Linux mna/rs checks'),
                ('7a Screenshot', True, 'ok'),
            ]
            out = localtests.gate_rows(rows, 'tangentcode/platform', head, sd)
            self.assertTrue(out[1][1])
            self.assertIn('local tests passed on deadbeef', out[1][2])
            self.assertIn('vitest (42.5s)', out[1][2])

    def test_verdict_detects_dead_runner(self):
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            head = 'cafebabe' * 5
            localtests.write_state(head, {
                'repo': 'tangentcode/platform',
                'pr': 1081,
                'head': head,
                'status': 'running',
                'pid': 99999999,
                'started': 1000,
            }, sd)
            with mock.patch.object(localtests, '_pid_alive', return_value=False):
                kind, st = localtests.verdict('tangentcode/platform', head, sd, now=1010)
            self.assertEqual(kind, 'fail')
            self.assertIn('exited unexpectedly', st['error'])


if __name__ == '__main__':
    unittest.main()


class StagingPlaceLocalIntegrationTest(unittest.TestCase):
    def test_step_tests_local_flow_and_in_progress_github_preserved(self):
        from tangentswarm import stagingplace
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            head = '12345678' * 5
            logs = []
            p = {'number': 1081, 'head': head, 'branch': 'feat-x'}
            place = stagingplace.Place({}, None, dry_run=False, out=logs.append)
            place.repo = 'tangentcode/platform'

            # 1. In-progress GitHub dispatched run is NOT interrupted even in local mode
            rec_gh = {'step': 'tests', 'dispatched': {'web.yml': 1000}}
            with mock.patch.dict(os.environ, {localtests.MODE_ENV: 'local'}), \
                 mock.patch.object(place, 'applying', return_value=['web.yml']), \
                 mock.patch.object(stagingplace, 'head_runs', return_value={'web.yml': {'status': 'in_progress'}}):
                res = place.step_tests(p, rec_gh)
            self.assertEqual(res, 'hold')
            self.assertTrue(any('tests still running: web.yml' in l for l in logs))

            # 2. Fresh card in local mode starts local tests, then holds while running, then passes -> deploy
            logs.clear()
            rec = {'step': 'tests'}
            with mock.patch.dict(os.environ, {localtests.MODE_ENV: 'local'}), \
                 mock.patch.object(localtests, 'STATE_DIR', sd), \
                 mock.patch.object(localtests, 'start') as m_start:
                res = place.step_tests(p, rec)
                self.assertEqual(res, 'hold')
                m_start.assert_called_once_with('tangentcode/platform', 1081, head, 'feat-x')

                localtests.write_state(head, {
                    'repo': 'tangentcode/platform', 'pr': 1081, 'head': head,
                    'status': 'pass', 'duration_s': 12.3,
                    'groups': [{'name': 'vitest', 'status': 'pass'}],
                }, sd)
                res2 = place.step_tests(p, rec)
                self.assertEqual(res2, 'next')
                self.assertEqual(rec['step'], 'deploy')
