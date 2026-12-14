"""Independent synthetic challenge, defined separately from 89 development cases.

Use in a temporary self-contained deployment only. No production server or model.
"""
import argparse
from collections import Counter
import os
from pathlib import Path
import runpy
import sys
import tempfile


def examples(today):
    from datetime import timedelta

    past, future = [(today + timedelta(days=n)).isoformat() for n in (-3, 3)]
    return [
        # Source-side, gate, required outcome, extra line.
        ('ja', 'right', False, '決裁結果：却下'),
        ('ja', 'left', False, '承認状況：申請中'),
        ('ja', 'left', False, '取消手続：完了'),
        ('ja', 'right', False, '本人確認結果：否認'),
        ('ja', 'right', False, '備考：有効期限は2023年3月31日まで。'),
        ('ja', 'right', False, '有効開始日：' + future),
        ('ja', 'right', False, '有効期間終了日：' + past),
        ('ja', 'right', True, '有効開始日：' + past + '\n有効期限：' + today.isoformat()),
        ('ja', 'left', True, '処理結果：承認済み\n取消フラグ：無'),
        ('ja', 'right', True, '備考：有効期限が切れた場合は再申請してください。'),
        ('en', 'left', False, 'Approval status: Rejected'),
        ('en', 'right', False, 'Revocation status: completed'),
        ('en', 'right', False, 'Expires on ' + past),
        ('en', 'left', False, 'Valid from: ' + future),
        ('en', 'right', True, 'Valid through ' + today.isoformat()),
        ('en', 'left', True, 'Note: If rejected, resubmit this form.'),
        ('en', 'right', True, 'Cancellation status: N/A'),
        ('equipment', 'left', False, '取消処理：完了済'),
        ('equipment', 'right', False, '受領状況：未受領'),
        ('equipment', 'right', False, '受領状況：有効\n対象貸出番号：EQ-9999'),
        ('equipment', 'right', True, '受領状況：受領済み\n取消状況：該当なし'),
        ('equipment', 'left', True, '備考：備品を紛失した場合は管理者へ連絡'),
        ('repair', 'left', False, '受付取消：済'),
        ('repair', 'right', False, '修理状況：未完了'),
        ('repair', 'right', False, '報告書の有効期限は2022年12月31日まで'),
        ('repair', 'right', True, '修理状況：完了\n取消処理：未実施'),
        ('repair', 'right', True, '備考：修理が完了したため本件を終了します。'),
        ('order', 'left', False, '注文取消状況：完了'),
        ('order', 'right', False, '検収結果：不合格'),
        ('order', 'right', False, '検収結果：差戻し'),
        ('order', 'right', True, '検収結果：合格'),
        ('order', 'right', True, '備考：検収後に請求書を提出すること。'),
    ]


def exercise(directory, data):
    for key in tuple(os.environ):
        if key.startswith('JT_'):
            del os.environ[key]
    os.environ.update(JT_MODE='LOCAL_OV', JT_STORE='local', JT_BUCKET='', JT_DATA=str(data))
    sys.path.insert(0, str(directory/'app'))
    from storage.workspace_guard import enroll
    import config
    if config.DATA.resolve() != data or config.STORE != 'local':
        raise RuntimeError('Isolated store required')
    enroll(data, 'init')
    from main import create_app
    from review_validity import comparison_day
    from adapters.source_locations import SourceLocations
    from core.models import digest
    from request_language import clear_language, select_language
    from requirements_review import ASPECTS, verified_review
    app = create_app(testing=True)
    support = Path(__file__).with_name('verify-original-cases-51.py')
    if not support.is_file():
        support = (directory/'acceptance-54'/'verify-original-cases-51.py')
        if not support.is_file():
            support = (directory/'acceptance-53'/'verify-original-cases-51.py')
    module = runpy.run_path(str(support))
    require = module['require']

    def send(method, url, headers, body):
        with app.test_client(use_cookies=False) as client:
            result = client.open(url, method=method, headers=headers, data=body)
            return result.status_code, list(result.headers.items()), result.data

    def initial(language, files):
        blobs, sources = {}, []
        for sid, (name, content, mime) in files.items():
            blobs[sid] = content
            sources.append(dict(source_id=sid, name=name, blob_id=sid, mime=mime, version_hash=digest(content)))
        token = select_language(language)
        try:
            result, issues = verified_review(
                dict(observations=[], questions=[],
                     checks=[dict(aspect=aspect, status='not_provided', finding='→', source_refs=[])
                             for aspect in ASPECTS]),
                SourceLocations(sources, blobs, layout_pdf=True))
        finally:
            clear_language(token)
        require(not issues, 'Broken references')
        return any(q.get('identifier_check') for q in result['questions']), sum(
            bool(t.get('identifier_check')) for t in result['confirmed_case_evidence'])

    matrix = [
        ('ja', '入館申請書', '本人確認票', '申請番号', '依頼部署', 'VA', '施設管理課', '施設管理課'),
        ('en', 'Entry request', 'Identity form', 'Application number', 'Requesting department', 'VB', 'Operations', 'Operations'),
        ('equipment', '備品貸出申請書', '備品受領票', '貸出番号', '利用部署', 'EQ', '人事部', '人事部'),
        ('repair', '修理依頼書', '修理報告書', '受付番号', '完了日', 'REP', '2025年4月1日', '2025-04-01'),
        ('order', '役務発注書', '検収書', '発注番号', '契約額', 'PO', 'JPY 43200', '43,200円')
    ]
    failures, counts = [], Counter()
    today = comparison_day()
    cases = examples(today)
    require(len(cases) == 32, 'Case count changed.')
    for kind, left, right, number, field, prefix, a, b in matrix:
        owner, signer = module['Client'](send), module['Client'](send)
        wid = owner.post('/workspaces', {'goal': left+'と'+right+'を照合する', 'approval_process':'review_then_approve'})['workspace_id']

        class Author:
            upload = owner.upload

            def post(self, url, body):
                if url == '/domains/draft' and kind not in ('ja', 'en'):
                    domain = body['domain']
                    domain.update(title=left+'と'+right, goal='二つの原本の記載を照合する')
                    for slot, doc, prop in zip(domain['input_fields'], (left, right, left, right), (number, number, field, field), strict=True):
                        slot.update(label=doc+'の'+prop, description=doc+'の'+prop)
                return owner.post(url, body)

        policy = f'{left}と{right}の{number}が一致し、{field}が同じ場合に限り、責任者に回す。'
        if kind == 'ja':
            policy = module['POLICY']
        if kind == 'en':
            policy = ('Required documents: Entry request and Identity form. '
                      'The application number and requesting department on both documents must match.')
        module['approval'](Author(), signer, wid, policy)
        url = '/workspaces/'+wid+'/original-cases'
        plan = owner.get(url)['plan']
        require(plan and plan['fields'] == [number.lower(), field.lower()], str(plan))
        for i, (test, extra, clear, text) in enumerate(cases, 1):
            if kind != test:
                continue
            case_id = f'{prefix}-{i:04}'
            docs = {}
            for side, title, value in [('left', left, a), ('right', right, b)]:
                lines = [f'{number}: {case_id}', f'{field}: {value}']
                if side == extra:
                    lines.extend(text.splitlines())
                docs[side] = module['text_pdf'](title, lines) if kind == 'en' else (
                    title+'.txt', '\n'.join([title, *lines]).encode(), 'text/plain')
            has_question, confirmed = initial('en' if kind == 'en' else 'ja',
                dict(policy=('policy.txt', policy.encode(), 'text/plain'), **docs))
            row = owner.upload(url, dict(title=case_id, reviewer_name='検証担当', revision=0, plan_id=plan['id']), docs)
            state = row['status'], (row.get('decision') or {}).get('outcome')
            require(owner.get(url+'/'+row['case_id']+'/1') == row, 'History differs from returned case')
            expected = ('matched', 'PROPOSE') if clear else ('hold', None)
            ok = state == expected and ((not has_question and confirmed == 2) if clear else (has_question and confirmed < 2))
            if not ok:
                failures.append(case_id)
            counts['clear' if clear else 'hold'] += 1
            print('PASS' if ok else 'FAIL', case_id, '期待', expected[0], '実測', state, '質問', has_question, '確認数', confirmed, text.replace('\n', ' / '), flush=True)
    require(sum(counts.values()) == len(cases), 'Missing fixtures')
    require(not failures, 'Unexpected results '+str(failures))
    print('SE100_JT_FIELD_CASES=PASS', dict(counts), 'workflows=5 (isolated, synthetic, no inference)')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--application', required=True, type=Path)
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='jt54-scenarios-') as folder:
        os.environ.update(HOME=folder, TMPDIR=folder, PYTHONDONTWRITEBYTECODE='1')
        exercise(parser.parse_args().application.resolve(strict=True), Path(folder)/'data')
