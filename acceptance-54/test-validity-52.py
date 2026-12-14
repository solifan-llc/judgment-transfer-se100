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


def exercise(application, data):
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

    check(POLICY == 'original-passages-v8', 'Legacy evidence policy.')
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
    jp = {
        False: [
            '申請状態：取消済み', '申請状況：取消済み', '申請ステータス：取消済み',
            '状態：取下げ済み', '状態：取り下げ済み', '状態：キャンセル済み',
            '取消フラグ：あり', '備考：この本人確認票は無効です。', '当該申請は取り消されました。',
            '状態：承認待ち', '状態：差戻し', '状態：却下', '状態：否認',
            '申請状況：', '受付状況：個別対応', '有効性：未確認', '【失効】',
            '状態：取消なし\n申請状況：却下', '状態：有効\n\n備考：この本人確認票は無効です。',
            '申請状況：有効\n\n対象申請番号：V-1000\n記録状態：取消',
            '状態：取り消されていません。但し失効しています。',
            '状態：取消かもしれない', '状態：取消ではないとは言えません',
            '有効期限：2020年1月1日', '有効期限：2026-02-29', '有効期限：不明',
            f'有効期限：{yesterday}', f'有効開始日：{tomorrow}',
            f'有効期限：{day}\n有効期限：{tomorrow}', '有効期間：2024-01-01〜2024-12-31'],
        True: [
            '状態：取り消されていません', '状態：取消なし', '状態：有効',
            '状態：取消の対象ではありません', '取消フラグ：無', '備考：取消の場合は管理者に連絡',
            '備考：この本人確認票は無効ではありません。', '状態：失効していません',
            '\n対象申請番号：V-2000\n申請状況：取消済み',
            '\n申請番号：V-2000\n申請状況：取消済み',
            f'有効期限：{day}', f'有効開始日：{day}', f'有効期間：{yesterday}〜{tomorrow}']}
    en = {
        False: [
            'Document status: Cancelled', 'Request status: Cancelled', 'Request status: Awaiting verification',
            'Status: Withdrawn', 'Status: Revoked', 'Note: This form is void.', 'Application state: pending',
            'Cancelled: Yes', 'Validity: Unknown', 'Validity: Not valid',
            'Status: Not cancelled. Record revoked.', 'Note: This document is no longer valid.',
            f'Valid until: {yesterday}', f'Valid from: {tomorrow}', 'Expiry date: 02/03/04'],
        True: [
            'Status: Not cancelled', 'Status: Active', 'Status: Not revoked', 'Cancelled: no',
            'Note: This document has not been cancelled.', 'Note: If cancelled, contact the issuer.',
            f'Valid through: {day}', f'Valid from: {yesterday}']}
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
                check((len(matches),len(qs)) == ((2,0) if ok else (0,2)), f'Initial mismatch {line!r}')
                row = owner.upload(url,body,docs)
                check(row['status'] == ('matched' if ok else 'hold'), f'Approved mismatch {line!r}')
                check((row['decision'] or {}).get('outcome') == ('PROPOSE' if ok else None),
                      f'Unexpected approved decision {line!r}')
                check(owner.get(f"{url}/{row['case_id']}/1") == row, 'History changed.')
                if not ok:
                    for q in qs:
                        check('有効' in q['question'] or 'validity' in q['question'], q)
                        check({r['source_id'] for r in q['source_refs']} == {'policy','left','right'}, q)
                    for entry in [*qs,*row['checks']]:
                        check(any(line.splitlines()[-1] in r['quote'] for r in entry['source_refs']),
                              f'Blocking evidence not quoted: {line!r}')
                    if line == '申請状況：取消済み':
                        amended = owner.upload(url,{**body,'case_id':row['case_id'],'revision':1},
                                               {'right':v['form']('本人確認票','V-1000','総務部')})
                        check(amended['status']=='matched' and amended['previous_record_hash']==row['record_hash']
                              and owner.get(f"{url}/{row['case_id']}/1")==row, 'Invalidation was lost on correction.')
                if '有効期限' in line or 'Valid through' in line or 'Valid from' in line:
                    check(raw.get('validity_day')==day.isoformat() and
                          row['checks'][0]['records'][1].get('validity_day')==day.isoformat(),
                          'Dated evidence not pinned to its comparison day.')
                counts['clear' if ok else 'hold'] += 1
        print('PASS',lang,'TXT' if lang=='ja' else 'PDF',sum(map(len,cases.values())),
              '件、初回整理と承認後照合、原文・履歴・否定表現・有効期間',flush=True)

    payment = (
        '社員本人宛ての領収書は、経理が本人の立替額と決済完了を確認する。',
        '領収書\n領収書番号: R-11\n発行者: 東旅館\n宛名: 佐藤 花子 様',
        '支払明細\n対象領収書番号: R-11\n対象領収書発行者: 東旅館\n支払者: 佐藤 花子\n立替額: 18,600円\n決済状態: 完了',
        '対象領収書番号: R-22')
    delivery = (
        '納品完了後に請求します。','請求書\n請求書番号: R-11\n請求元: 東旅館',
        '納品記録\n対象請求書番号: R-11\n対象請求元: 東旅館\n納品完了日: 2025-12-09', '対象請求書番号: R-22')
    for policy,doc,proof,other in (payment,delivery):
        for target,extra,ok in [('right','\n\n備考: この記録は無効です。',False),
                                ('left','\n\n処理状況: 取消済み',False),
                                ('right','\n\n'+other+'\n申請状況: 取消済み',True),
                                ('right','\n\n備考: 取り消されていません',True)]:
            raw = initial('ja',{sid:(sid+'.txt',(text+(extra if target==sid else '')).encode(),'text/plain')
                                for sid,text in [('policy',policy),('left',doc),('right',proof)]})
            check(bool(raw['confirmed_case_evidence'])==ok and bool(raw['questions'])!=ok,
                  f'Incorrect payment/delivery evidence scope: {extra}')
            if not ok:
                check(any(extra.splitlines()[-1] in r['quote'] for q in raw['questions'] for r in q['source_refs']),
                      'Missing payment/delivery blocker.')
    print(f'SE100_JT_VALIDITY=PASS checks={sum(counts.values())} clear={counts["clear"]} '
          f'hold={counts["hold"]} related_proofs=8 (isolated, no inference)',flush=True)


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--application',type=Path,required=True)
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='jt54-validity-') as temp:
        exercise(ap.parse_args().application.resolve(strict=True),Path(temp)/'data')
