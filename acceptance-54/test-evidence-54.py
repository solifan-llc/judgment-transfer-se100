"""Exercise validity gates with the real reference checker and both approved TXT/PDF paths.

No production socket, user data or inference. Events are UTC+09:00 calendar days.
"""
import argparse
from collections import Counter
from datetime import timedelta
import os
from pathlib import Path
import runpy
import sys
import tempfile


def exercise(application, data, suite):
    for key in tuple(os.environ):
        if key.startswith('JT_'):
            del os.environ[key]
    os.environ.update(JT_MODE='LOCAL_OV', JT_STORE='local', JT_DATA=str(data), JT_BUCKET='')
    sys.path.insert(0, str(application / 'app'))
    v = runpy.run_path(str(Path(__file__).with_name('verify-original-cases-51.py')))
    check = v['require']
    from storage.workspace_guard import enroll
    import config
    check(config.DATA.resolve() == data and config.STORE == 'local', 'Expected isolated store.')
    enroll(data, 'init')
    from main import create_app
    from adapters.source_locations import SourceLocations
    from core.models import digest
    from request_language import clear_language, select_language
    from requirements_review import ASPECTS, verified_review
    from review_validity import comparison_day, valid_snapshot
    from review_grounding import POLICY

    check(POLICY == 'original-passages-v8', 'Outdated evidence policy')
    app = create_app(testing=True)

    def send(method, url, headers, body):
        with app.test_client(use_cookies=False) as client:
            r = client.open(url, method=method, headers=headers, data=body)
            return r.status_code, list(r.headers.items()), r.data

    def initial(language, files):
        sources, blobs = [], {}
        for sid, (name, content, mime) in files.items():
            blobs[sid] = content
            sources.append(dict(source_id=sid, name=name, blob_id=sid,
                                mime=mime, version_hash=digest(content)))
        token = select_language(language)
        try:
            result, issues = verified_review(
                dict(observations=[], questions=[],
                     checks=[dict(aspect=aspect, status='not_provided', finding='→',
                                  source_refs=[]) for aspect in ASPECTS]),
                SourceLocations(sources, blobs, layout_pdf=True))
        finally:
            clear_language(token)
        check(not issues, 'Unresolved evidence references.')
        return result

    day = comparison_day()
    yesterday, tomorrow = (day + timedelta(days=n) for n in (-1, 1))
    check(valid_snapshot({}) and valid_snapshot({'validity_day': day.isoformat()})
          and not valid_snapshot({'validity_day': yesterday.isoformat()}), 'Dated review reused outside its day.')



    if suite=='base42':
        jp = {False: [
                    '状態：取消済み', '取消処理：完了', '取消状況：完了', '取消フラグ：有効',
                    '失効処理：完了', '備考：本人確認票は未承認です。','備考：この本人確認票は承認待ちです。',
                    '有効期限は2001年1月1日まで', '有効期限：2001-01-01', '対象申請番号：V-9999'],
              True: ['状態：有効','取消処理：なし', '有効期限は2099年1月1日まで',
                     '対象申請番号：V-1000', '状態：完了']}
        en = {False: ['Status: Cancelled','Cancellation status: completed','Note: This form is pending approval.',
                      'Expires 2001-01-01', 'Valid through 2001-01-01', 'Valid until 2001-01-01'],
              True: ['Cancellation status: none','Valid through 2099-01-01', 'Status: Approved']}

    elif suite=='plus15':
        jp = {False: ['未承認の本人確認票です', '本人確認区分：未確認','申請状況：完了\n取消処理：処理済','有効期限は2001年1月1日まで。','状態：有効\n返金手続き：完了'],
              True: ['備考：取消の場合は管理者に連絡', '取消フラグ：なし', '有効期限は2099年1月1日まで。','備考：未承認の場合は担当者に連絡']}
        en = {False: ['Cancellation status: approved','Valid through 2001-01-01.','Cancellation status: pending'],True:['Valid through 2099-01-01.','Cancellation status: no','Note: If cancelled, contact the issuer.']}

    elif suite=='independent':
        jp={False:[
             '承認結果：否決', '状態：有効\n取消処理結果：完了', '確認票の有効期限は2000年5月1日です。', '備考：当該本人確認票は審査中です。',
             '承認区分：未承認', '状態：有効\n受付取消済：有', '有効期限：2000-01-01\n更新状況：完了','取消状況：取消済み'],
            True:['取消処理：該当なし','有効期限：2099年5月1日','備考：本人確認票は承認済みです。','取消状況：なし']}
        en={False:['Cancellation process status: complete','Approval status: Awaiting approval','Application outcome: Denied',
                   'Valid through 2004-02-29','Note: This document is awaiting verification.','This document is no longer valid.'],
            True:['Valid until 2099-03-01','Note: If the document is expired, please contact the administrator.']}
    results=[]
    failures = []
    counts = Counter()
    for lang, cases in [('ja', jp), ('en', en)]:
        owner, signer = v['Client'](send), v['Client'](send)
        policy = v['POLICY'] if lang == 'ja' else (
            'Required documents: Entry request and Identity form. '
            'The application number and requesting department on both documents must match.')
        wid = owner.post('/workspaces', dict(goal=v['WID_GOAL'],
                         approval_process='review_then_approve'))['workspace_id']
        v['approval'](owner, signer, wid, policy)
        url = f'/workspaces/{wid}/original-cases'
        body = dict(title='V-1000', reviewer_name='照合担当者', revision=0, plan_id=owner.get(url)['plan']['id'])
        en_fields = ['Application number: V-1000', 'Requesting department: Facilities']
        left = (v['form']('入館申請書', 'V-1000', '総務部') if lang == 'ja' else
                v['text_pdf']('Entry request', en_fields))
        for ok, examples in cases.items():
            for line in examples:
                right = (('本人確認票.txt', ('本人確認票\n申請番号：V-1000\n依頼部署：総務部\n'+line).encode(),
                          'text/plain') if lang == 'ja' else v['text_pdf']('Identity form', [*en_fields, line]))
                docs = dict(left=left, right=right)
                raw = initial(lang, dict(policy=('policy.txt',policy.encode(),'text/plain'), **docs))
                matches = [x for x in raw['confirmed_case_evidence'] if x.get('identifier_check')]
                qs = [q for q in raw['questions'] if q.get('identifier_check')]

                row=owner.upload(url,body,docs)

                pair = (len(matches), len(qs), row['status'], (row['decision'] or {}).get('outcome'))
                wanted = (2, 0, 'matched', 'PROPOSE') if ok else (0, 2, 'hold', None)
                check(owner.get(f"{url}/{row['case_id']}/1")==row, 'History changed.')
                counts['original_'+('clear' if ok else 'hold')] += 1
                results.append(('original',lang,line,ok,wanted,pair))
                if pair != wanted:
                    failures.append(('original',lang,line,wanted,pair))
    payment = (
        '社員本人宛ての領収書は、経理が本人の立替額と決済完了を確認する。',
        '領収書\n領収書番号: R-11\n発行者: 東旅館\n宛名: 佐藤 花子 様',
        '支払明細\n対象領収書番号: R-11\n対象領収書発行者: 東旅館\n支払者: 佐藤 花子\n立替額: 18,600円\n決済状態: 完了',
        '対象領収書番号: R-22')
    delivery = (
        '納品完了後に請求します。','請求書\n請求書番号: R-11\n請求元: 東旅館',
        '納品記録\n対象請求書番号: R-11\n対象請求元: 東旅館\n納品完了日: 2025-12-09', '対象請求書番号: R-22')



    examples = [
        (payment, [
            (True, '', ''), (True, 'R-11','A-2026'), (False,'R-11','TBD'),
            (False,'R-11','N/A'), (False,'R-11','UNKNOWN'),
            (False, '決済状態: 完了','決済状態: 完了\n返金状況: 完了'),
            (False,'支払者: 佐藤 花子','支払者: 鈴木 花子')]),
        (delivery, [
            (True, '', ''), (True,'2025-12-09',day.isoformat()), (True,'2025-12-09','2025年12月9日'),
            (False,'R-11','TBD'), (False,'R-11','N/A'), (False,'R-11','UNKNOWN'),
            (False,'2025-12-09','2099-12-09'), (False,'2025-12-09',tomorrow.isoformat()),
            (False,'2025-12-09','2025/12-09'), (False,'2025-12-09','2025-02-29'),
            (False,'2025-12-09','2025-12-09\n取消処理: 完了')])]
    if suite=='plus15':
        examples=[]
    elif suite=='independent':
        examples=[
            (payment,[(False,'R-11','PENDING'),(False,'R-11','NONE'),(False,'決済状態: 完了','決済状態: 完了\n返金処理: 完了'),
                      (False,'決済状態: 完了','決済状態: 完了\n払戻処理: 完了'),
                      (False,'決済状態: 完了','決済状態: 完了\n本人立替額: 1,000円'),
                      (True,'決済状態: 完了','決済状態: 完了\n返金状況: なし'),
                      (True,'R-11','TR-0221-01')]),
            (delivery,[(False,'R-11','TBC'),(False,'2025-12-09','2099年12月9日'),(False,'2025-12-09','2025-12-09\n検収状況: 取消済み'),
                       (False,'2025-12-09','2025-12-09\n納品取消処理: 完了'),(True,'2025-12-09','2024/2/29')])]
    for base, cases in examples:
        policy,doc,proof,other=base
        for ok,frm,to in cases:
            raw=initial('ja',{sid:(sid+'.txt',text.replace(frm,to).encode(),'text/plain') for sid,text in [('policy',policy),('left',doc),('right',proof)]})
            result=(len(raw['confirmed_case_evidence']),len(raw['questions']))
            wanted=(1,0) if ok else (0,1)
            counts['proof_'+('clear' if ok else 'hold')] += 1
            results.append(('proof',doc.splitlines()[0],to or '原票どおり',ok,wanted,result))
            if result!=wanted:
                failures.append(('proof',doc.splitlines()[0],to,wanted,result))
    import json
    expected_count={'base42':42,'plus15':15,'independent':32}
    check(len(results)==expected_count[suite], 'Unexpected test count')
    if failures:
        for rr in results: print('CASE',json.dumps(rr,ensure_ascii=False))
    print('counts',dict(counts))
    for pair in failures:
        print('FAIL',pair)
    print('mismatches', Counter(item[0] for item in failures))
    check(not failures, 'New evidence regression ' + suite)

if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--application',type=Path,required=True)
    os.umask(0o077)
    args=ap.parse_args()
    # Each suite runs in a fresh interpreter to avoid cross-store state.
    import subprocess
    if os.environ.get('JT_CHALLENGE_CHILD') in ('base42','plus15','independent'):
        with tempfile.TemporaryDirectory(prefix='jt54-evidence-') as temp:
            suite = os.environ['JT_CHALLENGE_CHILD']
            os.environ.update(HOME=temp, TMPDIR=temp, PYTHONDONTWRITEBYTECODE='1')
            exercise(args.application.resolve(strict=True),Path(temp)/'data',suite)
    else:
        for suite in ('base42','plus15','independent'):
            subprocess.run([sys.executable,'-B',str(Path(__file__).resolve()),'--application',str(args.application.resolve())],
                           check=True,env=dict(os.environ,JT_CHALLENGE_CHILD=suite))
        print('SE100_JT_EVIDENCE_CASES=PASS cases=89 hold=60 clear=29 (synthetic JA/EN, no inference)')
