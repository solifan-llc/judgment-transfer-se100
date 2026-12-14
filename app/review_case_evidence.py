"""Verify that an original record belongs to the case under review."""
from core import calendar_fields
import re

from review_materials import normal
from review_validity import assess, comparison_day


_UNCERTAIN_VALUE = re.compile(r'(?:n/?a|none|unknown|tbd|pending|unspecified|not recorded|null|tbc|not assigned)', re.I)
_NUMBER = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._/-]{1,63}$')
_YEN = re.compile(r'^[¥￥]?\s*([0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)\s*円?$')
_POSITIVE_PAYMENT = frozenset(('完了', '済', '済み', '支払済み', '決済済み', 'settled', 'paid'))
_RECEIPT_ISSUER = ('発行者', '発行元', '領収書発行者', 'Issuer', 'Merchant')
_PAYMENT_ISSUER = ('対象領収書発行者', '領収書発行者', 'Receipt issuer')
_PAYMENT_PAYER = ('支払者', 'カード名義', '本人名義', 'Payer', 'Cardholder')
_PAYMENT_AMOUNT = ('本人支払額', '本人が支払った額', '本人立替額', '支払額', '立替額', 'Amount paid')
_PAYMENT_TITLES = ('支払明細', 'カード明細', '精算明細', '決済明細', '決済記録', '支払記録', 'Payment record', 'Card statement')
_STATUS = ('状態', '記録状態', '記録区分', '取引状態', '処理区分', '有効性', 'Status', 'Record status')
_TRANSACTION = {
    'invoice': (('請求書', 'Invoice'), ('請求書番号', 'Invoice No', 'Invoice number'),
                ('対象請求書番号', '請求書番号', 'Related invoice number', 'Invoice number', 'Invoice No')),
    'order': (('発注書', '注文書', 'Purchase order'), ('発注番号', '注文番号', 'Purchase order number'),
              ('対象発注番号', '対象注文番号', '発注番号', '注文番号', 'Purchase order number')),
    'shipment': (('出荷指示書', '出庫指示書', 'Shipping order'), ('出荷番号', 'Shipment number'),
                 ('対象出荷番号', '出荷番号', 'Shipment number')),
    'case': (('案件票', '作業指示書', '検査指示書', '点検指示書', '申請書', 'Case record', 'Work order', 'Inspection order'),
             ('案件番号', 'Case number', 'Work order number'), ('対象案件番号', '案件番号', 'Case number', 'Work order number')),
}
_ORIGIN = {
    'invoice': (('請求元', '発行者', '発行元', 'Invoice issuer'), ('対象請求元', '対象請求書発行者', 'Related invoice issuer')),
    'order': (('発注元', '発注者', 'Ordering party'), ('対象発注元', '対象発注者', 'Related ordering party')),
}


def _one(values):
    return next(iter(values)) if len(values) == 1 else None


def _number(record, names):
    value = _one(record.values(*names))
    return value if (value and record.count(*names) == 1 and _NUMBER.fullmatch(value)
                     and not _UNCERTAIN_VALUE.fullmatch(value)) else None


def _present_name(value):
    return ''.join(normal(value).removesuffix('様').casefold().split())


def _blockers(source, number, aliases, day):
    """A separated status note still belongs to the evidence unless independently scoped."""
    scoped = []
    for row in source.records:
        other = _number(row,aliases)
        if other and other != number:
            continue
        scoped.append(row)
    verdict = assess(scoped,day=day)
    return [] if verdict.status == 'readable' else list(verdict.refs)


def _unique_refs(refs):
    unique = {}
    for ref in refs:
        unique.setdefault((ref['source_id'], ref['locator']), ref)
    return list(unique.values())


def payment_evidence(material, address_ref, addressee, related, *, day=None):
    """Require one receipt identity and co-located payer, amount and settlement fields."""
    own_numbers = ('領収書番号', 'No', 'Receipt No', 'Receipt number')
    linked_numbers = ('対象領収書番号', '領収書番号', 'Related receipt number', 'Receipt number')
    sections = [row for row in material.records if row.values(*own_numbers)] if material.actual else []
    if len(sections) != 1 or address_ref not in sections[0].passages:
        return [], []
    receipt = sections[0]
    number = _number(receipt, own_numbers)
    issuer = _one(receipt.values(*_RECEIPT_ISSUER))
    if not number or receipt.example:
        return [], list(receipt.values(*own_numbers).values())
    blocked = _blockers(material,number,own_numbers,day)
    if blocked:
        return [], blocked

    amounts, proven, ambiguous = set(), [], []
    for source in related:
        if source is material or (source.actual and source.headed(_PAYMENT_TITLES)):
            if source is not material and any(number in row.values(*linked_numbers) for row in source.records):
                blocked = _blockers(source,number,linked_numbers,day)
                if blocked:
                    ambiguous.extend(blocked)
                    continue
            for row in source.records:
                same_original = source is material and row is receipt
                refs = row.values(*linked_numbers)
                if not same_original and (source is material or number not in refs):
                    continue
                if not same_original and (not issuer or row.count(*linked_numbers) != 1
                                          or _one(row.values(*_PAYMENT_ISSUER)) != issuer):
                    ambiguous.extend(refs.values())
                    continue
                if row.example:
                    continue
                payers = row.values(*_PAYMENT_PAYER)
                amount_fields = row.values(*_PAYMENT_AMOUNT)
                states = row.values('決済状態', '決済状況', '支払状態', '支払状況', 'Settlement status', 'Payment status')
                if (any(_present_name(name) != _present_name(addressee) for name in payers)
                        or any(state.casefold() not in _POSITIVE_PAYMENT for state in states)):
                    ambiguous.extend((*payers.values(), *states.values()))
                    continue
                values = {int(match[1].replace(',', '')) for value in amount_fields
                          if (match := _YEN.fullmatch(value)) and len(match[1]) <= 24}
                amounts.update(values)
                if amount_fields and (len(values) != 1 or len(amount_fields) != 1 or min(values, default=0) <= 0):
                    ambiguous.extend(amount_fields.values())
                elif payers and amount_fields and states:
                    proven.extend((*payers.values(), *amount_fields.values(), *states.values()))
                    if not same_original:
                        proven.extend((*refs.values(), *row.values(*_PAYMENT_ISSUER).values()))
    if len(amounts) > 1:
        ambiguous.extend(proven)
    if ambiguous or not proven:
        return [], _unique_refs(ambiguous)
    originals = (*receipt.values(*own_numbers).values(), *receipt.values(*_RECEIPT_ISSUER).values())
    return _unique_refs((*originals, *proven)), []


def completion_evidence(action, rule_source, documents, titles, date_fields, *, day=None):
    """An independently identified current case and a dated original must agree."""
    day = day or comparison_day()
    priorities = ('invoice', 'order', 'case') if action in ('請求', '支払', 'invoice', 'bill', 'pay') else ('shipment', 'order', 'case')
    scope_refs, identified = [], []
    for kind in priorities:
        headings, own, links = _TRANSACTION[kind]
        targets = [material for material in documents if material.actual and material.headed(headings)
                   and material.source['source_id'] != rule_source['source_id']]
        if targets:
            for target in targets:
                if target.passages:
                    scope_refs.append(target.passages[0])
                for row in target.records:
                    if row.count(*own) and not _number(row, own):
                        scope_refs.extend(row.values(*own).values())
                    if not row.example and (number := _number(row, own)):
                        identified.append((target, number, row.values(*own)[number]))
            break
    if len(targets) != 1 or len(identified) != 1:
        return [], _unique_refs(scope_refs)
    target, number, binding = identified[0]
    blocking = _blockers(target,number,own,day)
    if blocking:
        return [], _unique_refs((binding,*blocking))
    qualifiers, expected_issuer = (), None
    origin_evidence = []
    if kind in _ORIGIN:
        origins, qualifiers = _ORIGIN[kind]
        original = next(row for row in target.records if _number(row, own) == number)
        entries = original.values(*origins)
        if not (expected_issuer := _one(entries)):
            return [], [binding]
        origin_evidence = list(entries.values())
    proved, ambiguous = [], []
    completed_days = set()
    for document in documents:
        if not document.actual or document is target or not document.headed(titles):
            continue
        if not any(number in row.values(*links) for row in document.records):
            continue
        blocking = _blockers(document,number,links,day)
        if blocking:
            ambiguous.extend(blocking)
            continue
        for row in document.records:
            matches = row.values(*links)
            if number not in matches:
                continue
            dates = row.values(*date_fields)
            days = {calendar_fields.parse(value) for value in dates}
            if row.example:
                continue
            related_issuer = row.values(*qualifiers)
            if (row.count(*links) != 1 or (dates and (None in days or len(days) != 1 or max(days) > day))
                    or (qualifiers and _one(related_issuer) != expected_issuer)):
                ambiguous.extend((*matches.values(), *related_issuer.values(), *dates.values(), *row.values(*_STATUS).values()))
            elif days:
                completed_days.update(days)
                proved.extend((*matches.values(), *related_issuer.values(), *dates.values()))
    if len(completed_days) > 1:
        ambiguous.extend(proved)
    if ambiguous or not proved:
        return [], _unique_refs((binding, *ambiguous))
    return _unique_refs((binding, *origin_evidence, *proved)), []
