"""Short mixed workload on the isolated SE100 candidate only.

Run all live review checks once. While an asynchronous review is actually
running, other cookie jars approve, execute and reopen rules and originals.
"""
from argparse import ArgumentParser
from importlib.util import module_from_spec, spec_from_file_location
import json
import math
import os
from pathlib import Path
import sys
from time import monotonic, sleep

ROOT = Path(__file__).resolve().parent
JOBS = '/requirements/review-jobs'


def load(name):
    spec = spec_from_file_location(name.replace('-', '_'), ROOT / (name + '.py'))
    helper = module_from_spec(spec)
    spec.loader.exec_module(helper)
    return helper


def require(ok, note):
    if not ok:
        raise RuntimeError(note)


def staging(app, sock):
    tmp = Path.cwd().resolve()
    require(tmp.parent == Path('/tmp') and tmp.name.startswith('jt51-')
            and tmp.stat().st_uid == os.getuid() and not tmp.stat().st_mode & 0o077
            and os.getenv('HOME') == str(tmp) and os.getenv('JT_DATA') == str(tmp / 'workspace')
            and sock == tmp / 'jt.sock' and sock.is_socket() and sock.resolve() == sock
            and sock.stat().st_uid == os.getuid() and os.getenv('JT_MODE') == 'LOCAL_OV'
            and os.getenv('JT_STORE') == 'local' and os.getenv('JT_CODE_HASH') == (app / 'CODE_HASH').read_text().strip(),
            'This workload requires the private stage-51 candidate and its temporary socket.')


def summary(values):
    series = sorted(values)
    return {'n': len(series), 'p95_ms': round(1000 * series[math.ceil(.95 * len(series)) - 1], 1),
            'max_ms': round(1000 * series[-1], 1)}


def mixed(app, sock):
    quality = load('verify-review-quality')
    reliability = load('verify-reliability-51')
    product = reliability.product
    timings = {k: [] for k in ('approve', 'rule', 'history', 'original')}
    job_ids, traces, receipts = set(), set(), set()
    durations, concurrent = [], []
    started_job = quality.wait_review

    def measured(label, request, *args, **kwargs):
        start = monotonic()
        result = request(*args, **kwargs)
        timings[label].append(monotonic() - start)
        return result

    def second_workflow(in_progress):
        owner = product.live_client(sock)
        signer = product.live_client(sock)
        wid, source, approval = reliability.draft_trial(owner, '【隔離検証】資料整理中に別業務を処理')
        approved = measured('approve', signer, '/approval-requests/confirm', body=approval)
        require(approved['version'] == 0, 'The separate workflow approval was lost.')
        body = reliability.trial_request(owner, wid, 2)
        run = owner('/runs', body=body)['run_id']
        rows = []
        for expected in ('handoff', 'hold'):
            step = measured('rule', owner, f'/runs/{run}/step', body={})
            row = step['receipt']
            require(step['terminal'] and row['action_id'] == expected and row['receipt_id'] not in receipts,
                    'Missing, repeated or incorrect decision while reviewing.')
            receipts.add(row['receipt_id'])
            rows.append(row)
        saved = owner('/history/fix', body={'run_id': run, 'reviewer_name': '検証担当'})
        history = '/history/' + saved['record_id']
        require(saved['snapshot']['receipts'] == rows and measured('history', owner, history) == saved,
                'Evidence did not replay exactly.')
        original = f'/history/{approved["record_id"]}/sources/{source["source_id"]}'
        require(measured('original', owner, original, raw=True) == product.POLICY.encode(),
                'An approved original changed during the review.')
        still_running = in_progress()
        signer(history, status=404)
        signer(original, raw=True, status=404)
        return still_running

    def tracked(api, wid, goal):
        began = monotonic()
        observed = {'id': None, 'attempted': False}

        def request(path, **kw):
            job = api(path, **kw)
            if path == JOBS:
                jid = job['job_id']
                require(jid not in job_ids, 'The review reused another submission.')
                job_ids.add(jid)
                observed['id'] = jid
                if job['status'] in ('queued', 'retrying'):
                    sleep(.15)
                    job = api(JOBS + '/' + jid)
            jid = observed['id']
            if (jid and path in (JOBS, JOBS + '/' + jid) and job.get('status') == 'running'
                    and not observed['attempted']):
                require(job['job_id'] == jid, 'The running review changed.')
                observed['attempted'] = True

                def in_progress():
                    current = api(JOBS + '/' + jid)
                    require(current['job_id'] == jid, 'The active job was replaced.')
                    return current['status'] == 'running' and current.get('attempts') == job.get('attempts')

                if second_workflow(in_progress):
                    concurrent.append(jid)
            return job

        # Preserve the existing queue, timeout, evidence policy, and trace checks.
        result = started_job(request, wid, goal)
        require(result['trace_id'] and result['trace_id'] not in traces, 'A review trace was reused.')
        traces.add(result['trace_id'])
        durations.append(monotonic() - began)
        return result

    quality.wait_review = tracked
    quality.live(app, sock)
    require(len(durations) == len(traces) == len(job_ids) == 5, 'Expected all five ordinary reviews.')
    require(concurrent, 'No full independent workflow was observed between two running states of one review.')
    require(len(receipts) == 2 * len(timings['approve']) == len(timings['rule']),
            'A mixed-workload decision is missing.')
    counts = {'submitted': len(job_ids), 'completed': len(durations), 'bracketed_workflows': len(concurrent),
              'distinct_decisions': len(receipts), 'review_to_result': summary(durations),
              **{k: summary(v) for k, v in timings.items()}}
    print('SE100_JT_MIXED_SHORT=PASS ' + json.dumps(counts, separators=(',', ':')), flush=True)
    return counts


if __name__ == '__main__':
    sys.dont_write_bytecode = True
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--application', type=Path, required=True)
    parser.add_argument('--socket', type=Path, required=True)
    cfg = parser.parse_args()
    try:
        staging(cfg.application, cfg.socket)
        mixed(cfg.application.resolve(strict=True), cfg.socket)
    except Exception as exc:
        parser.exit(1, f'SE100_JT_MIXED_SHORT=FAIL {type(exc).__name__} {exc}\n')
