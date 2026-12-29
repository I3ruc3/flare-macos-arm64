from pathlib import Path
import sys
import unittest
from unittest.mock import call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import retry_build as retry


class RetryTests(unittest.TestCase):
    def setUp(self):
        self.run_info = dict(id=95, run_attempt=1, status='completed',
                             conclusion='failure', head_sha='abc')
        self.job = dict(name='build', id=12, labels=['macos-15'], runner_id=0,
                        runner_name='', steps=[], conclusion='cancelled',
                        check_run_url='https://api.github.com/repos/a/b/check-runs/34')
        self.annotations = [dict(annotation_level='failure', message=retry.NO_RUNNER)]
        self.posts = []
        self.sleep = self.enterContext(patch.object(retry.time, 'sleep'))
        self.enterContext(patch.object(retry, 'api', side_effect=self.api))

    def api(self, path, method='GET'):
        if method == 'POST':
            self.posts.append(path)
            self.run_info['run_attempt'] += 1
            self.job['id'] += 1
            return
        if path == 'actions/workflows/build.yml/runs?branch=main&per_page=1':
            return {'workflow_runs': [self.run_info]}
        if path == 'branches/main':
            return {'commit': {'sha': 'abc'}}
        if path == f"actions/runs/95/attempts/{self.run_info['run_attempt']}/jobs":
            return {'jobs': [self.job]}
        if path == 'check-runs/34/annotations':
            return self.annotations
        self.fail(f'Unexpected API call: {method} {path}')

    def test_three_retries_with_fresh_job_ids(self):
        retry.retry(95, 1, 'abc')
        self.assertEqual(self.posts, [f'actions/jobs/{i}/rerun' for i in (12, 13, 14)])
        self.assertEqual(self.sleep.call_args_list.count(call(1800)), 3)

    def test_manual_reruns_count_towards_limit(self):
        self.run_info['run_attempt'] = 3
        retry.retry(95, 3, 'abc')
        retry.retry(95, 4, 'abc')
        self.assertEqual(len(self.posts), 1)

    def test_no_retry_for_assigned_started_or_unrelated_jobs(self):
        for change in (dict(runner_id=123), dict(runner_name='mac'),
                       dict(steps=[{'name': 'Compile', 'conclusion': 'failure'}]),
                       dict(name='publish'), dict(labels=['ubuntu-latest']),
                       dict(conclusion='success')):
            with self.subTest(change=change), patch.dict(self.job, change):
                retry.retry(95, 1, 'abc')
        self.sleep.assert_not_called()
        self.assertFalse(self.posts)

    def test_capacity_notice_alone_or_manual_cancellation_is_insufficient(self):
        self.annotations = [dict(annotation_level='notice', message='Capacity constraints')]
        retry.retry(95, 1, 'abc')
        self.run_info['conclusion'] = 'cancelled'
        retry.retry(95, 1, 'abc')
        self.sleep.assert_not_called()
        self.assertFalse(self.posts)

    def test_recheck_after_delay(self):
        for change in (dict(id=96), dict(run_attempt=2), dict(status='in_progress'),
                       dict(conclusion='success'), dict(head_sha='def')):
            with self.subTest(change=change), patch.dict(self.run_info):
                self.sleep.side_effect = lambda _: self.run_info.update(change)
                retry.retry(95, 1, 'abc')
                self.assertFalse(self.posts)

    def test_stop_polling_when_runner_starts(self):
        self.run_info.update(run_attempt=2, status='in_progress', conclusion=None)
        self.job.update(runner_id=123)
        self.assertFalse(retry.failed_again(95, 2))
        self.sleep.assert_called_once_with(60)

    def test_stop_on_success_or_superseded_attempt(self):
        self.run_info.update(run_attempt=2, conclusion='success')
        self.assertFalse(retry.failed_again(95, 2))
        self.run_info.update(run_attempt=3, conclusion='failure')
        self.assertFalse(retry.failed_again(95, 2))
