"""Retry a build only when GitHub could not assign a hosted macOS runner."""
import json
import os
import subprocess
import time

MAX_ATTEMPTS = 4  # Includes the original attempt and any manual reruns.
DELAY = 30 * 60
NO_RUNNER = 'The job was not acquired by Runner of type hosted even after multiple attempts'


def api(path, method='GET'):
    endpoint = f"repos/{os.environ['GITHUB_REPOSITORY']}/{path}"
    data = subprocess.check_output(['gh', 'api', '--method', method, endpoint], timeout=60)
    return json.loads(data) if data else None


def latest():
    runs = api('actions/workflows/build.yml/runs?branch=main&per_page=1')
    return runs['workflow_runs'][0]


def build_job(run_id, attempt):
    jobs = api(f'actions/runs/{run_id}/attempts/{attempt}/jobs')['jobs']
    return next((job for job in jobs if job['name'] == 'build'), None)


def unassigned(job):
    return (job and job['labels'] == ['macos-15'] and not job['runner_id']
            and not job['runner_name'] and not job['steps'])


def retry_target(run_id, attempt, sha):
    run = latest()
    if (run['id'] != run_id or run['run_attempt'] != attempt or run['head_sha'] != sha
            or run['status'] != 'completed' or run['conclusion'] != 'failure'
            or api('branches/main')['commit']['sha'] != sha):
        return None
    job = build_job(run_id, attempt)
    if not unassigned(job) or job['conclusion'] not in ('cancelled', 'failure'):
        return None
    check_id = int(job['check_run_url'].rsplit('/', 1)[1])
    annotations = api(f'check-runs/{check_id}/annotations')
    if any(a['annotation_level'] == 'failure' and a['message'] == NO_RUNNER
           for a in annotations):
        return job['id']
    return None


def failed_again(run_id, attempt):
    # Follow our own reruns without relying on GITHUB_TOKEN to trigger another workflow.
    for _ in range(30):
        time.sleep(60)
        run = latest()
        if run['id'] != run_id or run['run_attempt'] > attempt:
            return False
        if run['run_attempt'] == attempt:
            if run['status'] == 'completed':
                return run['conclusion'] == 'failure'
            job = build_job(run_id, attempt)
            if job and not unassigned(job):
                print('Runner assigned. Leaving the build to finish.')
                return False
    print('Stopped monitoring after 30 minutes. No additional rerun requested.')
    return False


def retry(run_id, attempt, sha):
    while attempt < MAX_ATTEMPTS:
        job_id = retry_target(run_id, attempt, sha)
        if not job_id:
            print('No eligible runner allocation failure on the latest main build.')
            return
        print(f'No runner for job {job_id}. Waiting 30 minutes before retrying.')
        time.sleep(DELAY)
        if retry_target(run_id, attempt, sha) != job_id:
            print('Build changed during the wait. Skipping retry.')
            return
        api(f'actions/jobs/{job_id}/rerun', method='POST')
        attempt += 1
        print(f'Requested attempt {attempt} of {MAX_ATTEMPTS} for run {run_id}.')
        if attempt == MAX_ATTEMPTS or not failed_again(run_id, attempt):
            return


if __name__ == '__main__':
    retry(int(os.environ['BUILD_RUN_ID']), int(os.environ['BUILD_ATTEMPT']),
          os.environ['GITHUB_SHA'])
