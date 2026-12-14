"""Build review questions from observable gaps in the current source set.

The provider may select quotations for review findings. It does not author the
questions shown to the operator. The rules here identify a limited set of
explicit requirements; other review topics remain open for source inspection.
"""
import re

from request_language import language
from review_case_evidence import completion_evidence, payment_evidence
from review_document_links import identifier_checks
from review_grounding import quoted_action_conflicts
from review_materials import label, materials, normal
from review_policies import proration
from review_validity import comparison_day, has_period


_SPLIT = re.compile(r'[。！？\n]|(?<=\w)\.(?:\s+|$)')
_OPTIONAL = re.compile(r'必要に応じ|任意|不要|例えば|も可|省略でき|しなくて(?:よい|良い)|'
                       r'しなくても(?:よい|良い)|しない場合|確認しない|提出しない|'
                       r'\b(?:if available|optional|for example|not required|do not|does not need)\b', re.I)
_JA_FILES = re.compile(
    r'(?P<items>[^\n。]{2,170}?)(?:を|と)(?:原本で|書類で)?(?:確認|照合|突合|添付|提出|参照)(?:する|します)$')
_JA_LIST = re.compile(r'(?:必要(?:な)?資料|必要書類|確認資料|提出書類|照合資料)\s*[:：]\s*(?P<items>[^。]{2,150})')
_EN_FILES = re.compile(
    r'(?:(?:required|supporting) (?:documents|records)\s*:\s*|\b(?:check|verify|compare|attach|submit)\s+(?:the\s+)?)'
    r'(?P<items>[^.;]{4,140})$', re.I)
_JA_FILE = re.compile(r'[^\s。、，,・:：！？()（）「」]{1,24}'
                      r'(?:書|票|簿|証|明細|記録|ログ|台帳|控え|一覧|報告|証憑|資料|ファイル)')
_EN_FILE = re.compile(r'(?:[a-z][a-z0-9-]*\s+){0,6}'
                      r'(?:form|request|approval|record|report|receipt|statement|log|invoice|certificate|register)',
                      re.I)
_SPLIT_JA_FILES = re.compile(r'[、，,・]|および|及び|ならびに|並びに|と')
_CONTEXT_PREFIX = re.compile(r'^(?:.{0,52}?(?:担当者が|経理が|担当が|では|については|の場合は|として|する際に))')
_JA_PREREQUISITE = re.compile(r'(?:成果物の?\s*)?(?P<task>納品|検収|受領|出荷|署名|検査|点検|決済|承認)'
                              r'\s*(?:の)?完了\s*後\s*[、，,に]?\s*(?:.{0,50}?)'
                              r'(?P<action>請求|支払|交付|発行|開始|引渡|適用|出荷)')
_EN_PREREQUISITE = re.compile(
    r'\bafter\s+(?:(?:the\s+)?completion\s+of\s+)?(?P<task>delivery|inspection|approval|payment|signing)'
    r'(?:\s+(?:is\s+)?completed)?\b.{0,45}\b(?P<action>invoice|bill|pay|issue|release|start|ship)\b', re.I)
_COMPLETION_RECORDS = {
    '納品': ('納品書', '納品記録', '納品完了日', '検収書', '検収記録'),
    '検収': ('検収書', '検収記録', '検収完了日'),
    '受領': ('受領書', '受領記録', '受領日'),
    '出荷': ('出荷票', '出荷記録', '出荷日'),
    '署名': ('署名記録', '署名日'),
    '検査': ('検査記録', '検査報告書', '検査完了日'),
    '点検': ('点検記録', '点検報告書', '点検完了日'),
    '決済': ('決済記録', '決済完了日'),
    '承認': ('承認票', '承認記録', '承認日'),
    'delivery': ('delivery note', 'delivery record', 'delivery completion date'),
    'inspection': ('inspection report', 'inspection record', 'inspection date'),
    'approval': ('approval form', 'approval record', 'approval date'),
    'payment': ('payment record', 'payment receipt', 'payment date'),
    'signing': ('signature record', 'signature date'),
}
# Only localize generated prompts. Evidence keys, exact record titles and
# quotations must still identify the original in its own language.
_TASK_EN = {
    '納品': 'delivery', '検収': 'acceptance', '受領': 'receipt', '出荷': 'shipment',
    '署名': 'signing', '検査': 'inspection', '点検': 'inspection', '決済': 'payment', '承認': 'approval',
}
_TASK_JA = {'delivery': '納品', 'inspection': '検査', 'approval': '承認', 'payment': '決済', 'signing': '署名'}
_PERSONAL_ADDRESS = re.compile(
    r'本人宛(?:て)?|(?:社員|従業員|申請者)(?:の|本人の?)?(?:個人名義|個人名宛て?|名義|氏名宛て?|個人宛て?)|'
    r'(?:従業員|社員|申請者)?個人名義|'
    r"\b(?:employee|claimant|travell?er|applicant)(?:['’]s)?(?: own| personal)? name\b|"
    r'\b(?:addressed|issued|made out) to (?:the )?(?:employee|claimant|travell?er|applicant)\b', re.I)
_PAYMENT_CHECK = re.compile(r'(?:経理|担当者).{0,30}確認|(?:立替|決済|支払).{0,45}(?:確認|照合)|'
                            r'\b(?:verify|confirm|check|review|consult|refer)\b', re.I)
_RECEIPT_CONTEXT = re.compile(r'領収書|立替|\breceipts?\b|\breimbursement\b', re.I)
_ADDRESSEE = re.compile(r'^(?:Sold\s+To|Received\s+from|Bill(?:ed)?\s+to|Addressee|宛名)'
                       r'(?:\s*[:：]\s*|\s+)(.{1,70}?)\s*$', re.I)
_COMPANY = re.compile(r'株式会社|合同会社|有限会社|法人|御中|\b(?:Inc|LLC|Ltd|Corp|Corporation|Company|Co)\b', re.I)
_NOT_SUBMITTED = re.compile(r'^(?:未提出|未作成|未登録|記録なし|記録無し|空欄|no record|not available)\s*[。.]?$', re.I)


def _personal_receipt_rule(evidence):
    previous_doc, previous_sentence = None, ''
    for sentence, ref, doc in evidence:
        receipt_context = _RECEIPT_CONTEXT.search(sentence)
        if not receipt_context and doc is previous_doc:
            receipt_context = _RECEIPT_CONTEXT.search(previous_sentence)
        if (doc.rule_source and receipt_context and _PERSONAL_ADDRESS.search(sentence)
                and _PAYMENT_CHECK.search(sentence) and not _OPTIONAL.search(sentence)):
            return ref
        previous_doc, previous_sentence = doc, sentence
    return None


def _documents_requested(sentence):
    if _OPTIONAL.search(sentence):
        return ()
    match = _JA_LIST.search(sentence) or _JA_FILES.search(sentence)
    if match:
        raw = _CONTEXT_PREFIX.sub('', match['items'].strip())
        if re.search(r'や|又は|または|いずれか|など', raw):
            return ()
        items = [item.strip() for item in _SPLIT_JA_FILES.split(raw)]
        if 1 <= len(items) <= 5 and all(_JA_FILE.fullmatch(item) for item in items):
            return tuple(items)
    match = _EN_FILES.search(sentence)
    if match:
        raw = match['items']
        if re.search(r'\b(?:or|such as|including)\b', raw, re.I):
            return ()
        items = [re.sub(r'^(?:the|a|an)\s+', '', item.strip(), flags=re.I)
                 for item in re.split(r',\s*|\s+and\s+', raw) if item.strip()]
        if 1 <= len(items) <= 5 and all(_EN_FILE.fullmatch(item) for item in items):
            return tuple(items)
    return ()


def _has_document(document, title):
    if not document.actual or not document.headed((title,)):
        return False
    return any(label(line) and label(line) != label(title) and not _NOT_SUBMITTED.fullmatch(normal(line))
               for ref in document.passages for line in ref['quote'].splitlines())


def _record_designations(task, evidence, records):
    matches = {}
    for sentence, ref, document in evidence:
        if not document.rule_source or _OPTIONAL.search(sentence):
            continue
        for name in records:
            if (re.search(re.escape(task) + r'.{0,18}(?:は|を)\s*' + re.escape(name) +
                          r'(?:で|から)(?:確認|照合)', sentence)
                    or re.search(r'\bverify\s+(?:completed\s+)?' + re.escape(task) +
                                 r'\s+(?:using|against|from)\s+(?:the\s+)?' + re.escape(name) + r'\b', sentence, re.I)):
                matches.setdefault(name, ref)
    return matches


def review_questions(resolver, *, validity_info=None):
    """Return confirmation questions, their accepted evidence, and rule conflicts."""
    ja = language() == 'ja'
    documents = list(materials(resolver))
    day = comparison_day()
    if validity_info is not None and any(has_period(row) for doc in documents for row in doc.records):
        validity_info['validity_day'] = day.isoformat()
    evidence = [(sentence.strip(), ref, document) for document in documents for ref in document.passages
                for sentence in _SPLIT.split(normal(ref['quote'])) if sentence.strip()]
    questions, verified, rule_conflicts = [], [], []

    def references(refs):
        unique = {(item['source_id'], item['locator']): item for item in refs}
        return list(unique.values())[:8]

    def question(aspect, text, reason, refs, *, code='evidence_needed'):
        item = {'aspect': aspect, 'question': text[:250], 'why_needed': reason[:350],
                'reason_code': code, 'source_refs': references(refs)}
        questions.append(item)
        return item

    for condition, (first, second), refs in quoted_action_conflicts(documents):
        rule_conflicts.append(references(refs))
        question('decision_conditions',
                 (f'「{condition}」場合は「{first}」と「{second}」のどちらを適用しますか。' if ja
                  else f'When “{condition}”, which action applies, “{first}” or “{second}”?'),
                 ('同じ条件に対する対応が資料間で異なります。' if ja
                  else 'The original sources prescribe different actions for the same condition.'), refs, code='rule_conflict')

    special_receipt_rule = _personal_receipt_rule(evidence)
    if special_receipt_rule:
        reviewed = set()
        for line, receipt, document in evidence:
            addressee = _ADDRESSEE.match(line)
            if not addressee or not document.actual:
                continue
            # A printed addressee can be a company or only an empty honorific.
            name = addressee[1].removesuffix('様').strip()
            if not name or _COMPANY.search(name) or _NOT_SUBMITTED.fullmatch(name):
                continue
            if not (document.headed(('領収書', 'Receipt', 'Hotel Receipt', 'Hotel folio'))
                    or _RECEIPT_CONTEXT.search(document.source['name'])
                    or any(row.values('領収書番号', 'Receipt number', 'Receipt No', 'No') for row in document.records)):
                continue
            identity = (receipt['source_id'], name)
            if identity in reviewed or receipt['source_id'] == special_receipt_rule['source_id']:
                continue
            reviewed.add(identity)
            proof, unclear = payment_evidence(document, receipt, name, documents, day=day)
            if proof:
                verified.append({'kind': 'personal_payment', 'aspect': 'required_information',
                                 'source_refs': references([receipt, *proof])})
                continue
            if unclear:
                reason = ('領収書番号、発行者、支払者、金額、決済状態のいずれかに確認が必要です。' if ja
                          else 'Verify the receipt number, issuer, payer, amount or settlement details.')
            else:
                reason = ('領収書の宛名から立替額と決済完了は確定できません。対応する原本を確認します。' if ja
                          else 'The addressee alone does not establish the amount paid or completed settlement.')
            question('required_information',
                     ('この領収書の本人立替額と決済完了を、どの支払明細で確認しますか。' if ja
                      else 'Which payment record verifies the employee’s payment against this receipt?'),
                     reason, [special_receipt_rule, receipt, *unclear], code='case_evidence_unverified')

    discrepancies, missing = proration(documents)
    for en, jp, refs in discrepancies:
        rule_conflicts.append(references(refs))
        question('decision_conditions',
                 (f'日割り計算の{jp}について、どの原文を適用しますか。' if ja
                  else f'Which original rule for {en} applies to the proration?'),
                 ('原文に異なる条件があります。適用する契約・対象期間を確認します。' if ja
                  else 'The original sources specify different rules. Confirm the applicable contract and period.'),
                 refs, code='rule_conflict')
    for terms, ref in missing:
        words = ('、' if ja else ', ').join(term[1 if ja else 0] for term in terms)
        question('decision_conditions',
                 (f'日割り計算の{words}は、どの資料や担当者の説明で確認できますか。' if ja
                  else f'Which source or operator explanation establishes {words} for proration?'),
                 ('原文に日割りの指定があります。対象額の算定条件を確認します。' if ja
                  else 'The source calls for proration. The calculation inputs need to be established.'), [ref])

    examined, requested = set(), set()
    for sentence, ref, document in evidence:
        match = _JA_PREREQUISITE.search(sentence) or _EN_PREREQUISITE.search(sentence)
        if not match or not document.rule_source or _OPTIONAL.search(sentence):
            continue
        task, action = match['task'].casefold(), match['action'].casefold()
        task_label = (_TASK_JA if ja else _TASK_EN).get(task, task)
        if (task, action) in examined:
            continue
        examined.add((task, action))
        date_fields = tuple(name for name in _COMPLETION_RECORDS[task] if name.endswith(('日', 'date')))
        titles = tuple(name for name in _COMPLETION_RECORDS[task] if name not in date_fields)
        designations = _record_designations(task, evidence, titles)
        if len(designations) > 1:
            refs = references([ref, *designations.values()])
            rule_conflicts.append(refs)
            question('exceptions_human_review',
                     (f'「{task_label}」完了の確認には、どの資料の指定を適用しますか。' if ja
                      else f'Which source designates the required verification record for {task_label}?'),
                     ('確認に使う証憑の指定が資料間で異なります。' if ja else 'The sources designate different evidence.'),
                     refs, code='rule_conflict')
            continue
        record = next(iter(designations), None)
        if validity_info is not None:
            validity_info['validity_day'] = day.isoformat()
        proof, unclear = completion_evidence(action, ref, documents, (record,) if record else titles, date_fields, day=day)
        if proof:
            verified.append({'kind': 'case_completion', 'activity': task, 'aspect': 'exceptions_human_review',
                             'source_refs': references([ref, *proof])})
            continue
        if record:
            requested.add(label(record))
            present = any(doc.headed((record,)) or label(record) == doc.display_name for doc in documents)
            msg = (f'「{record}」のうち、対象案件の完了を示す箇所を指定できますか。' if present else f'「{record}」を登録できますか。') if ja else (
                  f'Where does the {record} establish completion for the target case?' if present else f'Can you add the {record}?')
            refs = [ref, designations[record], *unclear]
        else:
            msg = (f'対象案件の「{task_label}」の完了をどの記録で確認しますか。' if ja
                   else f'Which record verifies that {task_label} is complete for the target case?')
            refs = [ref, *unclear]
        question('exceptions_human_review', msg,
                 ('対象資料と完了記録の対応、および実際の完了日を原本で確認します。' if ja
                  else 'The proof must identify the target case and establish an actual completion date.'),
                 refs, code='case_evidence_unverified')

    for field, titles, values, refs, status, operands in identifier_checks(
            evidence, documents, _documents_requested, _OPTIONAL, day=day):
        # A null value denotes an unresolved key. It makes no claim about file presence.
        comparison = {'field': field, 'records': [
            {'title': title, 'value': values[i] if i < len(values) else None} for i, title in enumerate(titles)],
            'status': status}
        blocked = [o for o in operands if o['document_status'] in
                   ('record_inactive','validity_uncertain','validity_expired')]
        if blocked:
            requested.update(label(title) for title in titles)
            for target, source in zip(comparison['records'], operands):
                target['document_status'] = source['document_status']
            names = '、'.join('「' + o['title'] + '」' for o in blocked) if ja else ' and '.join(
                o['title'] for o in blocked)
            text = (f'{names}の有効性を確認できますか。有効な原本で「{field}」を照合します。' if ja else
                    f'Can you confirm the validity of the {names} before comparing the {field}?')
            reason = ('原本の取消・有効期間・状態に確認が必要な記載があります。原本の該当箇所を確認してください。' if ja else
                      'Review the cited original for a cancellation, validity period or unresolved status.')
            item = question('required_information',text,reason,refs,code='case_evidence_unverified')
            item['identifier_check'] = comparison
            continue
        if status == 'unspecified_key':
            records = '・'.join(titles) if ja else ' and '.join(titles)
            text = ((f'「{records}」' if records else '対象の書類') + 'が同じ案件のものか、どの記載で照合しますか。' if ja
                    else f'Which field establishes that {records or "the documents"} belong to the same case?')
        elif status == 'unspecified_records':
            text = (f'「{field}」を照合する2点の原本を指定できますか。' if ja
                    else f'Which two originals should be compared using the {field}?')
        elif status == 'matched':
            verified.append({'kind': 'document_identifiers', 'aspect': 'required_information', 'identifier_check': comparison,
                             'source_refs': references(refs)})
            continue
        else:
            requested.update(label(title) for title in titles)
            if status == 'mismatch':
                text = (f'「{titles[0]}」の{field}は「{values[0]}」、「{titles[1]}」は「{values[1]}」です。'
                        '対象案件に対応する原本を確認できますか。' if ja else
                        f'The {field} is “{values[0]}” on the {titles[0]} and “{values[1]}” on the {titles[1]}. '
                        'Which original belongs to this case?')
            else:
                unresolved = [title for title, value in zip(titles, values) if value is None]
                names = '、'.join('「' + title + '」' for title in unresolved) if ja else ' and '.join(unresolved)
                text = (f'{names}で、対象案件の「{field}」が分かる原本を特定できますか。' if ja else
                        f'Which original establishes the {field} for the {names}?')
        item = question('required_information', text,
                        ('手順で指定された書類間の照合が完了していません。' if ja else
                         'The field comparison required by the procedure is unresolved.'),
                        refs, code='case_evidence_unverified')
        item['identifier_check'] = comparison

    for sentence, ref, document in evidence:
        if not document.rule_source:
            continue
        for name in _documents_requested(sentence):
            key = label(name)
            if key in requested or any(_has_document(doc, name) and doc is not document for doc in documents):
                continue
            requested.add(key)
            candidates = [doc.passages[0] for doc in documents if doc.passages and doc is not document
                          and (doc.display_name == key or doc.headed((name,)))]
            question('required_information',
                     (f'「{name}」の確認に使う資料を指定できますか。' if ja
                      else f'Which material should be used to check the {name}?'),
                     ('原文の手順で確認に使う資料です。記録の実体を原本で確認します。' if ja
                      else 'This record is required by the procedure. Confirm the actual record in the source.'),
                     [ref, *candidates])
    return questions, verified, rule_conflicts
