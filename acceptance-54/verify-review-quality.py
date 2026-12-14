"""Exercise the release's review contract through the ordinary API."""
import argparse
import io
import json
import os
from pathlib import Path
import re
import tempfile
import time
import sys
from uuid import uuid4


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def compact(value):
    return ''.join(value.split())


def named_questions(review):
    return [item['question'] for item in review['questions']]


def evaluate(api, files, goal, *, note=None):
    wid = api('/workspaces', body={'goal': goal})['workspace_id']
    for name, data in files:
        api('/sources', file=(wid, name, data))
    first = wait_review(api, wid, goal)
    if note is None:
        return first
    api('/sources', file=(wid, 'task-owner-explanation.txt', note.encode()))
    second = wait_review(api, wid, goal)
    require(first['trace_id'] != second['trace_id'] and first['source_hashes'] != second['source_hashes'],
            'Adding a supplement reused an older review result.')
    return first, second


def wait_review(api, wid, goal):
    job = api('/requirements/review-jobs', body={'workspace_id': wid, 'goal': goal})
    end = time.monotonic() + 230
    while job['status'] in ('queued', 'running', 'retrying') and time.monotonic() < end:
        time.sleep(.1 if getattr(api, 'local', False) else 2)
        job = api('/requirements/review-jobs/' + job['job_id'])
    require(job['status'] == 'completed',
            'Review did not complete: ' + job['status'] + ' ' + str((job.get('error') or {}).get('code', '')))
    review = api('/requirements/review-jobs/' + job['job_id'] + '/result')
    require(review.get('evidence_policy') == 'original-passages-v8', 'The revised evidence policy is missing.')
    require(review['trace_id'] == job.get('result_trace_id'), 'The job did not publish the result atomically.')
    return review


def actual_materials(app_path, api):
    folder = app_path / 'app/fixtures/demo_materials'
    trip = [(name, (folder / asset).read_bytes()) for name, asset in (
        ('国内出張の宿泊費確認手順.pdf', 'travel_procedure.pdf'),
        ('ホテル領収書.pdf', 'hotel_receipt.pdf'))]
    trip_note = ('経理は、申請者名、承認済みの出張期間、ホテル名、申請額を申請書、出張承認票、宿泊明細と照合します。'
                 '本人の立替額と決済完了は精算明細やカード明細で確認します。資料が足りなければ追加提出を依頼して'
                 '保留します。書類確認が終わったら上長に回し、経費精算の可否は上長が判断します。')
    first, second = evaluate(api, trip, '【更新検証】国内出張の宿泊費を照合する', note=trip_note)
    require(all(r.get('review_status') == 'partial' for r in (first, second)), 'Travel evidence must remain pending.')
    for review in (first, second):
        qs = named_questions(review)
        require(any('立替額' in q and '決済完了' in q for q in qs), 'The payment proof question is missing.')
        require(not any(re.search(r'出張承認票は必要|誰が判断|誰宛て|確認を終えた後、どのよう', q) for q in qs),
                'The reviewer reasked an answered requirement.')
        refs = [ref for q in review['questions'] for ref in q['source_refs'] if '宛名' in ref['quote']]
        require(any('宛名麗登様' in compact(ref['quote']) and ref['locator'].startswith('layout-page:') for ref in refs),
                'The receipt addressee was not read in visual order.')
    print('PASS 宿泊領収書と手順書、立替証憑、説明追加後の再質問防止', flush=True)

    invoice = [(name, (folder / asset).read_bytes()) for name, asset in (
        ('業務委託契約書.pdf', 'contract.pdf'), ('業務委託請求書.pdf', 'november_invoice.pdf'))]
    invoice_note = ('契約開始月は日割り計算を行います。日割り計算は、税抜月額をその月の暦日数で割り、'
                    '対象日数を掛けます。請求対象期間の初日と末日の両方を含めます。1円未満を切り捨てます。'
                    '11月16日から30日までの15日分は'
                    '税抜45,000円、消費税4,500円、税込49,500円です。納品完了が確認できないときは保留します。')
    first, second = evaluate(api, invoice, '【更新検証】業務委託料の11月度請求', note=invoice_note)
    require(any('日割り' in q and '分母' in q for q in named_questions(first)), 'The original lacks the calculation basis.')
    require(not any('日割り' in q for q in named_questions(second)), 'The documented calculation was requested again.')
    require(any('納品' in q and '記録' in q for q in named_questions(second)), 'Delivery proof is still needed.')
    require(not any(re.search(r'補填|差額|対処法|90,000', q) for r in (first, second) for q in named_questions(r)),
            'A presumed billing difference or an answered question was displayed.')
    print('PASS 契約・請求書、月額と日割り条件、納品根拠、説明追加後の再質問防止', flush=True)


def local_checks(app_path):
    from adapters.evidence import validate_ref
    from adapters.pdf_layout import layout_pages
    from adapters.source_locations import SourceLocations
    from core.models import digest
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    from request_language import clear_language, select_language
    from requirements_review import ASPECTS, verified_review

    folder = app_path / 'app/fixtures/demo_materials'
    receipt = (folder / 'hotel_receipt.pdf').read_bytes()
    contract = (folder / 'contract.pdf').read_bytes()
    invoice = (folder / 'november_invoice.pdf').read_bytes()
    require('宛名麗登様' in compact(layout_pages(receipt)[0]), 'Addressee order')
    require('月額90,000円（税抜）は、成果物納品完了後' in compact(layout_pages(contract)[0]), 'Contract row order')
    invoice_rows = [compact(line) for line in layout_pages(invoice)[0].splitlines()]
    require(any('小計消費税請求金額' in left and '45,000円4,500円49,500円' in right
                for left, right in zip(invoice_rows, invoice_rows[1:])), 'Invoice heading and figures')
    print('PASS PDFの宛名・契約条項・請求金額表の表示順', flush=True)

    token = select_language('ja')
    try:
        old = {'source_id': 'receipt', 'blob_id': 'receipt', 'version_hash': digest(receipt),
               'mime': 'application/pdf', 'name': 'ホテル領収書.pdf', 'pages': 1}
        resolver = SourceLocations([old], {'receipt': receipt}, layout_pdf=True)
        legacy = resolver.resolve({'source_id': 'receipt', 'locator': 'page:1'})
        revised = resolver.resolve({'source_id': 'receipt', 'locator': 'layout-page:1'})
        require('宛名麗登様' in compact(legacy['quote']) and '宛名麗登様' in compact(revised['quote'])
                and compact(legacy['quote']).index('TOMOHOTEL') < compact(legacy['quote']).index('No.0000001435')
                and compact(revised['quote']).index('No.0000001435') < compact(revised['quote']).index('TOMOHOTEL'),
                'Old and new citation identities')
        validate_ref(legacy, old, resolver.blobs)
        validate_ref(revised, old, resolver.blobs)
        fragment = next(resolver.passages(old))
        validate_ref(resolver.resolve({'source_id': 'receipt', 'locator': fragment['locator']}), old, resolver.blobs)
        false = {'question': '18,600円を誰が承認しましたか。', 'why_needed': '誤りの再現',
                 'aspect': 'completion', 'source_refs': [{'source_id': 'receipt', 'locator': 'page:1'}]}
        raw = {'summary': 'false claim', 'observations': [], 'checks': [
            {'aspect': aspect, 'status': 'not_provided', 'finding': '→', 'source_refs': []} for aspect in ASPECTS],
            'questions': [false]}
        checked, _ = verified_review(raw, resolver)
        require(not checked['questions'], 'A provider question with a valid locator escaped the gate.')
        raw['checks'][0].update(status='documented', finding='@source',
                                source_refs=[{'source_id': 'receipt', 'locator': 'page:1'}])
        verified, issues = verified_review(raw, resolver)
        require(issues and verified['checks'][0]['status'] == 'needs_clarification',
                'The former PDF reading order entered a new review.')
        print('PASS 旧版の引用を再現し、実在する引用先を付けた誤質問は表示しない', flush=True)
    finally:
        clear_language(token)

    def pdf(rotate=False, combined=False):
        pdf = PdfWriter()
        page = pdf.add_blank_page(width=300, height=180)
        font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'),
                                 NameObject('/BaseFont'): NameObject('/Helvetica')})
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
        content = DecodedStreamObject()
        first_run = b'BT /F1 11 Tf 1 0 0 1 150 90 Tm (Second) Tj '
        next_run = b'' if combined else b'ET BT /F1 11 Tf '
        content.set_data(first_run + next_run + b'1 0 0 1 20 90 Tm (First) Tj ET')
        page[NameObject('/Contents')] = pdf._add_object(content)
        if rotate:
            page.rotate(90)
        return pdf.write(io.BytesIO())[1].getvalue()

    require(layout_pages(pdf()) == ['First Second'], 'A different PDF content order was not corrected.')
    require(layout_pages(pdf(combined=True)) == [None], 'Ambiguous placement inside one text run was accepted.')
    questionable = pdf(rotate=True)
    require(layout_pages(questionable) == [None], 'Unsupported orientation was accepted as reviewed.')
    return questionable


def other_workflows(api, questionable):
    policy = ('出荷の手順です。担当者が出荷指示書、検品記録を照合します。'
              '搬送ログは必要に応じて確認します。受領書を提出しなくてもよい。').encode()
    first = evaluate(api, [('出荷手順.txt', policy), ('出荷指示書.txt', '出荷指示書\n対象番号 S1'.encode())],
                     '出荷の初回確認')
    questions = named_questions(first)
    require(len(questions) == 1 and '「検品記録」' in questions[0], 'Existing documents or optional inputs were requested.')
    with_record = evaluate(api, [('出荷手順.txt', policy), ('出荷指示書.txt', '出荷指示書\n対象番号 S1'.encode()),
                                 ('検品記録.txt', '検品記録\n担当者が確認済み'.encode())], '出荷の証憑照合')
    require(not named_questions(with_record), 'The provided record was requested again.')
    contradicting = evaluate(api, [
        ('入庫の運用1.txt', '品番が一致した場合は「受入」とする。'.encode()),
        ('入庫の運用2.txt', '品番が一致した場合は「保留」とする。'.encode())
    ], '入庫対応を確認する')
    conflicts = [q for q in contradicting['questions'] if 'どちらを適用' in q['question']]
    require(len(conflicts) == 1 and len(conflicts[0]['source_refs']) == 2,
            'Conflicting explicit actions need both original sources.')
    decision = next(row for row in contradicting['checks'] if row['aspect'] == 'decision_conditions')
    require(decision['status'] == 'needs_clarification' and decision['source_refs'] == conflicts[0]['source_refs'],
            'The decision topic did not retain conflicting action evidence.')
    unreadable = evaluate(api, [('回転の確認が必要な資料.pdf', questionable)], '任意の業務')
    require(unreadable.get('review_status') == 'partial' and unreadable['unreadable_pdf_pages'],
            'The unreadable PDF did not hold for original inspection.')
    require(not unreadable['questions'], 'A question was invented from the unreadable page.')
    print('PASS 別業務の不足資料、既存資料と任意資料、矛盾した指示、配置不明なPDF', flush=True)


def distinguish_cases(api):
    receipt = [
        ('精算手順.txt', '本人宛ての領収書は経理担当者に確認する。'.encode()),
        ('領収書.txt', '領収書\n領収書番号: RCP-0123\n発行者: 東口旅館\n宛名: 領収 太郎 様'.encode())
    ]
    proof = '支払明細\n対象領収書番号: {}\n対象領収書発行者: 東口旅館\n支払者: 領収 太郎\n本人立替額: {}円\n決済状態: 完了'
    unlinked = ('別件カード明細.txt', proof.format('RCP-0367', '18,600').encode())
    matches = ('同じ取引の明細.txt', proof.format('RCP-0123', '18,600').encode())
    conflicts = ('同じ取引の別明細.txt', proof.format('RCP-0123', '19,000').encode())
    has_question = lambda review: any('立替額' in q for q in named_questions(review))
    require(has_question(evaluate(api, [*receipt, unlinked], '別の領収番号')),
            'An unrelated transaction was treated as a payment record.')
    require(not has_question(evaluate(api, [*receipt, matches, unlinked], '同じ領収番号を照合')),
            'A linked payment record was requested again.')
    require(has_question(evaluate(api, [*receipt, matches, conflicts], '同じ領収番号で金額が違う')),
            'Conflicting payment amounts were cleared.')
    delivery = [
        ('請求手順.txt', '納品完了後に請求します。'.encode()),
        ('案件票.txt', '案件票\n案件番号: PR-0001'.encode()),
        ('task-owner-explanation.txt', '納品完了は納品記録で確認します。'.encode())
    ]
    designated = named_questions(evaluate(api, delivery, '指定済みの完了記録'))
    require(any('「納品記録」を登録' in q for q in designated) and not any('どの記録' in q for q in designated),
            'The designated record type was asked for again.')
    actual = ('納品記録.txt', '納品記録\n対象案件番号: PR-0001\n納品完了日: 2026-11-30'.encode())
    require(not any('納品' in q for q in named_questions(evaluate(api, [*delivery, actual], '完了記録がある'))),
            'The current completion record was requested again.')
    print('PASS 書類種別は既知・現物は未提出の区別、別取引の証憑・同一取引の矛盾の保持', flush=True)


def documents(*values):
    return [(name + '.txt', text.encode()) for name, text in values]


def case_proof_regressions(api):
    receipt = documents(('手順', '社員本人宛ての領収書は経理担当者が確認します。'),
                        ('領収書', '領収書\n領収書番号: RCPT-709\n発行者: 東口旅館\n宛名: 山田 花子 様'))
    pay = ('支払明細\n対象領収書番号: RCPT-709\n対象領収書発行者: 東口旅館\n'
           '支払者: 山田 花子\n立替額: 1,000円\n決済状態: 完了')
    for description, data in (
        ('番号が同じ別発行者', pay.replace('東口旅館', '西口旅館')),
        ('完了と取消が併記', pay + '\n取引状態: 取消'),
        ('別の記録ブロック', pay.replace('支払者:', '\n支払者:')),
        ('同じ番号が二件分', pay.replace('支払者:', '対象領収書番号: RCPT-709\n支払者:')),
        ('不正な桁区切り', pay.replace('1,000', '1,00,0')),
        ('見本', '記入例\n' + pay)
    ):
        result = evaluate(api, receipt + documents(('明細', data)), description)
        require(not result['confirmed_case_evidence'] and any('立替額' in q for q in named_questions(result)), description)
    accepted = evaluate(api, receipt + documents(('明細', pay)), '発行者と番号が一致する実際の明細')
    positive = next((row for row in accepted['confirmed_case_evidence'] if row['kind'] == 'personal_payment'), {})
    require(len({ref['source_id'] for ref in positive.get('source_refs', [])}) == 2 and
            any('決済状態: 完了' in ref['quote'] for ref in positive.get('source_refs', [])),
            'A cleared receipt question must retain the matched original and settlement record.')
    second = documents(('第二領収書', '領収書\n領収書番号: RCPT-715\n発行者: 東口旅館\n宛名: 山田 花子 様'))
    after = evaluate(api, [*receipt, *second, *documents(('明細', pay))], '同じ氏名・別番号の領収書')
    require(len(after['confirmed_case_evidence']) == 1 and sum('立替額' in q for q in named_questions(after)) == 1,
            'Payment proof bled across two receipts with the same name.')

    invoice = documents(('手順', '納品完了後に請求します。'),
                        ('請求書', '請求書\n請求書番号: INV-2504\n請求元: 青葉社'))
    delivery = '納品記録\n対象請求書番号: INV-2504\n対象請求元: 青葉社\n納品完了日: 2026-12-09'
    for description, data in (
        ('別の請求番号', delivery.replace('INV-2504', 'INV-2505')),
        ('番号が同じ別の請求元', delivery.replace('青葉社', '南青葉社')),
        ('存在しない完了日', delivery.replace('2026-12-09', '2026-11-31')),
        ('記録が取消済み', delivery + '\n記録状態: 取消'),
        ('日付が予定', delivery.replace('納品完了日', '納品予定日'))
    ):
        result = evaluate(api, invoice + documents(('納品記録', data)), description)
        require(not result['confirmed_case_evidence'] and any('納品' in q for q in named_questions(result)), description)
    good = evaluate(api, invoice + documents(('納品記録', delivery)), '請求と納品の組み合わせが成立')
    require(any(row['kind'] == 'case_completion' and len({ref['source_id'] for ref in row['source_refs']}) == 3
                for row in good['confirmed_case_evidence']) and not any('納品' in q for q in named_questions(good)),
            'Failed to retain the case, policy and dated completion records together.')
    disputed = evaluate(api, invoice + documents(('納品記録', delivery),
                         ('第二記録', delivery.replace('2026-12-09', '2026-12-08'))), '同じ請求書に違う二つの納品日')
    require(not disputed['confirmed_case_evidence'] and any('納品' in q for q in named_questions(disputed)),
            'A disputed original completion date was treated as established.')
    print('PASS 発行者・請求元混在、記録の混合、取消、予定日、日付不一致と、一致した証憑の引用保持', flush=True)


def rule_regressions(api):
    orig = '契約開始月は暦日数で日割りします。請求対象期間の初日と末日の両方を含めます。1円未満を切り捨てます。'
    for label, contrary, word in (
        ('分母', orig.replace('暦日数', '営業日数'), '分母'),
        ('端数方式', orig.replace('切り捨てます', '切り上げます'), '端数'),
        ('端数単位', orig.replace('1円未満', '10円未満'), '端数'),
        ('日割り不要', '契約開始月は日割りを行いません。', '適用有無')
    ):
        first, second = evaluate(api, documents(('原契約', orig)), label, note=contrary)
        require(not first['rule_conflict'], 'A sole original is not a conflict.')
        require(second['rule_conflict'] and any(word in q['question'] and
                len({ref['source_id'] for ref in q['source_refs']}) == 2 for q in second['questions']),
                'A contrary explanation silently changed the original: ' + label)
    scoped = evaluate(api, documents(('原契約', '契約番号: A-104\n' + orig),
                      ('別契約', '契約番号: B-104\n' + orig.replace('暦日数','営業日数'))), '契約ごとの条件')
    require(not scoped['rule_conflict'], 'Non-overlapping explicit contract scopes appeared as contradictory.')
    periods = evaluate(api, documents(('個別契約', orig + '\n' + orig.replace('開始月','終了月').replace('暦日数','営業日数'))),
                       '開始月と終了月で方法が異なる契約')
    require(not periods['rule_conflict'], 'Non-overlapping explicit billing periods appeared as contradictory.')
    partial = evaluate(api, documents(('契約', orig.replace('1円未満を', '端数を'))), '端数単位が書かれていない契約')
    require(any('処理の単位' in q for q in named_questions(partial)), 'A rounding method was treated as complete without its unit.')
    specimen = evaluate(api, documents(('手順', '担当者が検品記録を確認する。'),
                                        ('検品記録', '検品記録\n記入例\n検品日時: 2026-11-27')), '記入例から確定しない')
    require(any('検品記録' in q for q in named_questions(specimen)), 'A specimen cleared a request for an original.')
    empty = evaluate(api, documents(('手順', '担当者が検品記録を確認する。'),
                                     ('検品記録', '検品記録\n記録なし。')), '見出しだけの資料')
    require(any('検品記録' in q for q in named_questions(empty)), 'An absent record with a heading cleared a question.')
    print('PASS 契約間の適用範囲、分母・端数・適用有無の矛盾、見本による確定の防止', flush=True)


def snapshot_regression(adapter, client, api, csrf):
    from threading import Event

    headers = lambda: {'X-CSRF-Token': csrf, 'X-JT-Language': 'ja', 'Idempotency-Key': uuid4().hex}
    goal = '同じ内容のファイルを差し替える'
    wid = api('/workspaces', body={'goal': goal})['workspace_id']
    raw = '対象記録を確認する。'.encode()
    stored = api('/sources', file=(wid, 'task-owner-explanation.txt', raw))
    before = wait_review(api, wid, goal)
    response = client.post('/api/v1/sources', headers=headers(), data={
        'workspace_id': wid, 'source_id': stored['source_id'], 'file': (io.BytesIO(raw), '業務説明.txt')})
    require(response.status_code == 200, 'Replacing the material failed.')
    after = wait_review(api, wid, goal)
    require(before['source_hashes'] == after['source_hashes'] and before['source_signatures'] != after['source_signatures']
            and before['trace_id'] != after['trace_id'], 'An older review survived same-content role replacement.')

    prior_processor = adapter.processor
    entered, release = Event(), Event()
    def paused_processor(prompt, shape, limit):
        entered.set()
        require(release.wait(6), 'The test did not release the review worker.')
        return prior_processor(prompt, shape, limit)
    adapter.processor = paused_processor
    try:
        pending = api('/requirements/review-jobs', body={'workspace_id': wid, 'goal': goal, 'retry_review': True})
        require(entered.wait(6), 'The asynchronous review did not reach the model.')
        response = client.post('/api/v1/sources', headers=headers(), data={
            'workspace_id': wid, 'source_id': stored['source_id'],
            'file': (io.BytesIO(raw), 'task-owner-explanation.txt')})
        require(response.status_code == 200, 'Changing the source during review failed.')
    finally:
        release.set()
        adapter.processor = prior_processor
    end = time.monotonic() + 6
    while pending['status'] in ('queued', 'running', 'retrying') and time.monotonic() < end:
        time.sleep(.05)
        pending = api('/requirements/review-jobs/' + pending['job_id'])
    require(pending['status'] == 'stale', 'A result was published after its same-byte source role changed.')

    original = '契約開始月は暦日数で日割りする。'
    goal = '相反する規則で判断条件案を作る'
    wid = api('/workspaces', body={'goal': goal})['workspace_id']
    api('/sources', file=(wid, '原契約.txt', original.encode()))
    api('/sources', file=(wid, '補足.txt', original.replace('暦日数', '営業日数').encode()))
    wait_review(api, wid, goal)
    reply = client.post('/api/v1/domains/draft', headers=headers(), json={'workspace_id': wid, 'goal': goal})
    require(reply.status_code == 409 and reply.get_json()['error']['code'] == 'SOURCE_ACTION_CONFLICT',
            'Conflicting originals became an automatic draft.')
    print('PASS 同一バイト列の付け替えでも再整理し、矛盾した条件案の作成を止める', flush=True)


def live_receiving(api):
    inspection = documents(
        ('手順', '検査完了後に出荷する。担当者が検査記録を確認する。'),
        ('出荷指示書', '出荷指示書\n出荷番号: SHP-8124'),
        ('検査記録', '検査記録\n対象出荷番号: SHP-9012\n検査完了日: 2026-12-09'))
    first = evaluate(api, inspection, '【更新検証】別出荷の検査記録との取り違え防止')
    require(not first['confirmed_case_evidence']
            and any(q.get('reason_code') == 'case_evidence_unverified' and '検査' in q['question']
                    for q in first['questions']),
            'A foreign shipment was treated as having an actual inspection date.')
    print('PASS 出荷指示書と別出荷の検査原本を照合し、現物があっても対象案件を確認待ちにする', flush=True)


def local(app_path):
    sys.path.insert(0, str((app_path / 'app').resolve()))
    with tempfile.TemporaryDirectory(prefix='jt-review-check-') as temp:
        data = Path(temp)/'data'
        os.environ.update(JT_MODE='LOCAL_OV', JT_STORE='local', JT_DATA=str(data))
        os.environ.pop('JT_SESSION_SECRET',None)
        from storage.workspace_guard import enroll
        enroll(data, 'init')
        from main import create_app

        questionable = local_checks(app_path)
        app = create_app(testing=True)
        adapter = app.extensions['jt'].adapter
        called = []

        def select_excerpts(prompt, shape, limit):
            require('Do not resolve conflicting statements or generate questions.' in prompt and list(shape['properties']) == ['c'],
                    'The requirement model should only select evidence numbers.')
            called.append(prompt)
            return '{"c":[0,0,0,0,0,0]}', 1

        adapter.processor = select_excerpts
        client = app.test_client()
        csrf = client.get('/api/v1/session').get_json()['csrf']

        def api(path, *, body=None, file=None):
            headers = {'X-CSRF-Token': csrf, 'X-JT-Language': 'ja', 'Idempotency-Key': uuid4().hex}
            if file:
                workspace, name, raw = file
                response = client.post('/api/v1'+path, headers=headers,
                                       data={'workspace_id': workspace, 'file': (io.BytesIO(raw), name)})
            elif body is not None:
                response = client.post('/api/v1'+path, headers=headers, json=body)
            else:
                response = client.get('/api/v1'+path, headers=headers)
            require(response.status_code in (200, 201, 202), f'{path}: HTTP {response.status_code}')
            return response.get_json()

        api.local = True
        actual_materials(app_path, api)
        other_workflows(api, questionable)
        distinguish_cases(api)
        case_proof_regressions(api)
        rule_regressions(api)
        snapshot_regression(adapter, client, api, csrf)
        live_receiving(api)
        require(len(called) >= 6, 'The ordinary review job did not reach the injected model interface.')
        require(any('宛名麗登様' in compact(prompt) for prompt in called), 'The model was not given the revised reading order.')
        require(any('小計 消費税 請求金額' in prompt and '45,000円 4,500円 49,500円' in prompt for prompt in called),
                'The model was not given the resolved invoice rows.')
        print('SE100_JT_REVIEW_REGRESSION=PASS (local service with injected evidence selector)')


def live(app_path, socket):
    from http.cookies import SimpleCookie

    from device_acceptance import LocalConnection

    cookies = SimpleCookie()

    def api(path, *, body=None, file=None):
        method = 'GET'
        headers = {'Cookie': '; '.join(f'{k}={v.value}' for k, v in cookies.items()), 'X-JT-Language': 'ja'}
        payload = None
        if file:
            workspace, name, raw = file
            boundary = uuid4().hex
            headers['Content-Type'] = 'multipart/form-data; boundary=' + boundary
            prefix = (f'--{boundary}\r\nContent-Disposition: form-data; name="workspace_id"\r\n\r\n'
                      f'{workspace}\r\n--{boundary}\r\nContent-Disposition: form-data; name="file"; '
                      f'filename="{name}"\r\nContent-Type: application/pdf\r\n\r\n')
            if name.endswith('.txt'):
                prefix = prefix.replace('application/pdf', 'text/plain')
            payload = prefix.encode() + raw + f'\r\n--{boundary}--\r\n'.encode()
        elif body is not None:
            headers['Content-Type'] = 'application/json'
            payload = json.dumps(body, ensure_ascii=False).encode()
        if payload is not None:
            method = 'POST'
            headers['Idempotency-Key'] = uuid4().hex
            headers['X-CSRF-Token'] = token
        connection = LocalConnection(socket, timeout=15)
        try:
            connection.request(method, '/api/v1'+path, body=payload, headers=headers)
            response = connection.getresponse()
            data = json.loads(response.read())
            require(response.status in (200, 201, 202), f'{path}: HTTP {response.status}')
            for key, value in response.getheaders():
                if key.lower() == 'set-cookie':
                    cookies.load(value)
            return data
        finally:
            connection.close()

    health = api('/health')
    require(health['mode'] == 'LOCAL_OV' and health['package_version'] == '1.0.98-se100.54', 'Unexpected live build')
    token = api('/session')['csrf']
    actual_materials(app_path, api)
    live_receiving(api)
    print('SE100_JT_LIVE_REVIEW_QUALITY=PASS (SE100 model and original PDFs)')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--application', type=Path, required=True)
    parser.add_argument('--socket', type=Path)
    args = parser.parse_args()
    if args.socket:
        live(args.application, args.socket)
    else:
        local(args.application)
