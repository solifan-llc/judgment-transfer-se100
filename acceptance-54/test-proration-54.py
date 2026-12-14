"""Verify that scoped explanations fill only documented gaps. No live service or inference."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def exercise(root):
    sys.path.insert(0, str(root / 'app'))
    from adapters.source_locations import SourceLocations
    from core.models import digest
    from request_language import select_language, clear_language
    from requirements_review import ASPECTS, verified_review

    folder = root / 'app' / 'fixtures' / 'demo_materials'
    contract = [('contract.pdf', (folder / 'contract.pdf').read_bytes()),
                ('invoice.pdf', (folder / 'november_invoice.pdf').read_bytes())]
    supplied = json.loads((folder / 'kits.json').read_text(encoding='utf-8'))['contract-pdf']
    old = 'Document the reviewer’s method: use calendar days, include both endpoints and round down to a whole yen.'
    plain = 'Use calendar days. Include both dates. Round down to 1 yen.'
    count = 0

    def check(docs, note=None, lang='en'):
        nonlocal count
        sources, blobs = [], {}
        rows = list(docs)
        if note is not None:
            rows.append(('task-owner-explanation.txt', note.encode()))
        for index, (name, data) in enumerate(rows):
            sid = 's' + str(index)
            blobs[sid] = data
            sources.append(dict(source_id=sid, name=name, blob_id=sid, version_hash=digest(data),
                                mime='application/pdf' if name.endswith('.pdf') else 'text/plain'))
        token = select_language(lang)
        try:
            out, issues = verified_review(dict(observations=[], questions=[],
                checks=[dict(aspect=a, status='not_provided', finding='→', source_refs=[]) for a in ASPECTS]),
                SourceLocations(sources, blobs, layout_pdf=True))
        finally:
            clear_language(token)
        require(not issues, 'Invalid citation on ' + str(note))
        count += 1
        return out['questions']

    def calc(qs):
        return [q for q in qs if q['aspect'] == 'decision_conditions']

    first = check(contract)
    require(any('divisor' in q['question'] for q in calc(first)), 'Missing original calculation question')
    for text in (old, plain, supplied['en']['steps'][2][1][0],
                 'Prorate the monthly fee using calendar days. Include both endpoints. Round down to one yen.'):
        qs = check(contract, text)
        require(len(qs) == 1 and 'delivery' in qs[0]['question'] and '納品' not in qs[0]['question'],
                'Only the delivery record is outstanding after the explanation: ' + text)
        require(any(ref['source_id'] == 's0' and '納品' in ref['quote'] for ref in qs[0]['source_refs']),
                'Translated prompt must retain the original contract text')
    ja = check(contract, supplied['ja']['steps'][2][1][1], 'ja')
    require(len(ja) == 1 and '納品' in ja[0]['question'], 'Japanese delivery evidence')
    for text in ('For example, use calendar days, include both endpoints and round down to 1 yen.',
                 'Use calendar days, include both endpoints and round down to a whole yen?',
                 'Use calendar days, include both endpoints and do not round down to a whole yen.',
                 'Use calendar days, include both endpoints and round up or round down to 1 yen.',
                 'Use calendar days. Include both dates.', 'Round down to a whole yen.',
                 'Use calendar days for the last month. Include both dates. Round down to 1 yen.',
                 'Contract number: OTHER-91\n' + plain):
        require(calc(check(contract, text)), 'Ambiguous or separate explanation accepted: ' + text)
    for text in ('Use calendar days, include both endpoints and round down.',
                 'Prorate 90000 yen using calendar days, include both dates and round down.'):
        require(any('rounding unit' in q['question'] for q in calc(check(contract, text))),
                'Wrong unit inferred from the fee: ' + text)
    a = ('a.txt', b'Contract number: A-101\nProrate the first month using business days.')
    b = ('b.txt', b'Contract number: B-102\nProrate the first month.')
    conflict = calc(check([a], plain))
    require(any(q['reason_code'] == 'rule_conflict' and len({r['source_id'] for r in q['source_refs']}) == 2
                for q in conflict), 'A supplement overrode a conflicting contract')
    require(len(calc(check([a, b], plain))) == 2, 'Unscoped method was applied across two contracts')
    require(calc(check([b, ('other.txt', plain.encode())])), 'Unrelated text was treated as an explanation')
    require(not calc(check([('other.txt', b'Check signed agreement.')], plain)), 'New rule without an anchor')
    reverse = check([('terms.txt', b'After delivery, invoice the customer.')], lang='ja')
    require(any('納品' in q['question'] and 'delivery' in q['source_refs'][0]['quote'] for q in reverse),
            'Japanese prompt with an English source')
    print('SE100_JT_PRORATION=PASS checks=' + str(count) + ' (isolated, JA/EN, original PDF quotes, no inference)')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--application', type=Path, required=True)
    root = parser.parse_args().application.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix='jt-proration-') as scratch:
        for key in list(os.environ):
            if key.startswith('JT_'):
                del os.environ[key]
        os.environ.update(JT_MODE='LOCAL_OV', JT_STORE='local', JT_DATA=str(Path(scratch) / 'data'), HOME=scratch)
        exercise(root)
