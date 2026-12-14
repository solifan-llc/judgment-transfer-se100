"""Check explicitly required equality of fields across named originals."""
from decimal import Decimal
import re

from core import calendar_fields
from review_case_evidence import _number
from review_validity import assess, comparison_day
from review_materials import label, normal


_JA_FIELD = re.compile(r'([一-龯ァ-ヶA-Za-z]{1,16}(?:番号|ID))\s*(?:が|を|の|は)')
_EN_FIELD = re.compile(r'\b((?:[a-z]+[ -]){1,3}(?:numbers?|identifiers?|IDs?))\b', re.I)
_EN_PREFIX = re.compile(r'^(?:(?:the|both|their|same|matching|whose|have|identical|that) )+', re.I)
_EQUAL = re.compile(r'(?:が|は|も)\s*(?:同一|同じ|一致)|を(?:照合|突合)|\b(?:must match|match(?:es)?|must agree|are identical)\b', re.I)
_BOTH = re.compile(r'両方|両者|両資料|双方|両書類|各書類|両帳票|2枚|2つ|二つ|\bboth\b|\btheir\b', re.I)
_SAME_CASE = re.compile(r'(?:同一|同じ|同一の)(?:申請|案件|取引)|\bsame (?:application|case|transaction)\b', re.I)
_CHECK = re.compile(r'確認|照合|突合|確かめ|\b(?:verify|check|confirm|compare)\b', re.I)
_NEGATED = re.compile(r'一致し(?:なくて|なくても|ない)|(?:同一|同じ)で(?:ない|はない|なくても)|照合(?:は|を)?(?:しない|しなくて|不要)|'
                      r"\b(?:need not|needn['’]t|do(?:es)? not (?:need|have) to|must not|may|might) (?:match|agree)\b", re.I)
_UNCERTAIN_VALUE = re.compile(r'^(?:n/?a|na|none|unknown|tbd|pending|unspecified|not recorded|null)$', re.I)
_JA_PAIR = re.compile(r'(?:^|[、。:「])\s*([一-龯ァ-ヶA-Za-z0-9]{1,24}(?:書|票|簿|明細|記録|台帳))'
                      r'(?:と|および|及び)([一-龯ァ-ヶA-Za-z0-9]{1,24}(?:書|票|簿|明細|記録|台帳))の')
_EN_PAIR = re.compile(r'\b(?:on|between|in)\s+(?:the )?([a-z0-9 -]{1,50}?(?:form|request|record|report|statement|invoice|certificate))'
                      r'\s+and\s+(?:the )?([a-z0-9 -]{1,50}?(?:form|request|record|report|statement|invoice|certificate))\b', re.I)


def _field(sentence):
    ja = _JA_FIELD.search(sentence)
    if ja:
        return ja[1]
    match = _EN_FIELD.search(sentence)
    if match:
        name = _EN_PREFIX.sub('', match[1].strip())
        # English prose normally uses a plural where each record has one value.
        return re.sub(r'(numbers|identifiers|ids)$', lambda m: m[1][:-1], name, flags=re.I)
    return None


# Read each named operand in a conjunction, including attributes other than identifiers.
_JA_NAME = r'[一-龯々ァ-ヶA-Za-z0-9_-]{1,32}'
_JA_JOIN = r'および|及び|ならびに|並びに|と|、|・'
_JA_MATCH = re.compile(
    rf'({_JA_NAME}(?:(?:{_JA_JOIN}){_JA_NAME})*)\s*(?:の(?:両方|双方|すべて|全て))?\s*'
    r'(?:が|は|も|を)\s*(?:一致|同一|同じ|照合|突合)')
_ALSO_JA = re.compile(rf'^(?:また[、,]?\s*)?({_JA_NAME})\s*も\s*(?:一致|同一|同じ|照合|突合)')
_ALSO_EN = re.compile(r'^(?:the\s+)?([a-z][a-z0-9 -]{0,60}?)\s+'
                      r'(?:must also (?:match|agree)|must (?:match|agree) (?:as well|too))$', re.I)
_EN_MATCH = re.compile(
    r'\b(?:the\s+)?([a-z][a-z0-9 -]{0,62}(?:number|identifier|id|code|date|amount|total|price|fee))'
    r'\s+and\s+(?:the\s+)?([a-z][a-z0-9 -]{0,62}?)\s+(?:on both (?:documents|forms|records)\s+)?'
    r'(?:must match|must agree|are identical)\b', re.I)
_CHOICE = re.compile(r'または|もしくは|又は|いずれか|\b(?:either|or)\b', re.I)
_UNKNOWN = re.compile(r'未定|未確認|未確定|不明|空欄|記載なし|該当なし|未記入|未提出|確認中|なし|[-—–/]+', re.I)
_ID_FIELD = re.compile(r'(?:番号|ID|コード)$|\b(?:number|identifier|id|code)$', re.I)
_DAY_FIELD = re.compile(r'(?:年月日|日付|点検日|検査日|受付日|申請日|発行日|開始日|終了日|完了日)$|\bdate$', re.I)
_MONEY_FIELD = re.compile(r'(?:金額|請求額|申請額|支払額|決済額|精算額|立替額|受領額|報酬額|契約額|税込額|税抜額)$|'
                          r'\b(?:amount|total|price|fee)$', re.I)
_MONEY = re.compile(r'(?:(JPY|USD|EUR)\s*)?(-?(?:[0-9]{1,18}|[0-9]{1,3}(?:,[0-9]{3}){1,5})(?:\.[0-9]{1,2})?)'
                    r'(?:\s*(円|JPY|USD|EUR))?', re.I)


def _calendar_field(field):
    return bool(_DAY_FIELD.search(field) or calendar_fields.declared({'type':'string','label':field}))


def _money(value):
    match = _MONEY.fullmatch(value)
    if not match:
        return None
    before, amount, after = match.groups()
    currencies = {'JPY' if unit == '円' else unit.upper() for unit in (before, after) if unit}
    if len(currencies) != 1:
        return None
    currency = currencies.pop()
    amount = Decimal(amount.replace(',',''))
    if currency == 'JPY' and amount != amount.to_integral_value():
        return None
    return currency, amount


def comparison_fields(sentence):
    en = _EN_MATCH.search(sentence)
    if en:
        return tuple(dict.fromkeys(value.strip() for value in en.groups()))
    found = []
    for match in _JA_MATCH.finditer(sentence):
        names = re.split(_JA_JOIN, match[1])
        # A Japanese title referring to a document is not a comparable field.
        found.extend(name for name in names if name not in ('両方', '双方', '両者', '全て')
                     and not name.endswith(('書', '票', '記録', '明細', '台帳')))
    if found:
        return tuple(dict.fromkeys(found))
    first = _field(sentence)
    return (first,) if first else ()


def _comparisons(evidence, requested_titles, optional):
    """Bind explicit 'also' only to the immediately preceding nonblank clause in this document."""
    previous = None
    pending = None
    for sentence, ref, doc in evidence:
        if pending:
            japanese = _ALSO_JA.search(sentence)
            more = japanese or _ALSO_EN.search(sentence)
            if (more and pending['fields'] and pending['titles'] and previous[0] is doc
                    and not (optional.search(sentence) or _NEGATED.search(sentence) or _CHOICE.search(sentence))):
                extra = comparison_fields(sentence) if japanese else (more[1].strip(),)
                pending['fields'] = tuple(dict.fromkeys((*pending['fields'], *extra)))
                if pending['source_refs'][-1] != ref:
                    pending['source_refs'].append(ref)
                previous = (doc, (), ref)
                continue
            yield pending
            pending = None
        if not doc.rule_source:
            previous = None
            continue
        prior = previous
        previous = (doc, requested_titles(sentence), ref)
        if optional.search(sentence) or _NEGATED.search(sentence):
            continue
        fields = comparison_fields(sentence) if _EQUAL.search(sentence) else ()
        if not fields and not (_SAME_CASE.search(sentence) and _CHECK.search(sentence)):
            continue
        pair = _JA_PAIR.search(sentence) or _EN_PAIR.search(sentence)
        refs = [ref]
        if pair:
            titles = pair.groups()
        elif _BOTH.search(sentence):
            titles = prior[1] if prior and prior[0] is doc else ()
            if titles:
                refs = [prior[2], ref]
        else:
            continue
        if len(titles) != 2 or label(titles[0]) == label(titles[1]):
            titles = ()
        if _CHOICE.search(sentence):
            # Alternative branches need an explicit interpretation before comparing.
            fields = ()
        pending = {'fields': fields, 'titles': titles, 'source_refs': refs, 'clause': sentence}
    if pending:
        yield pending


def comparison_requirements(evidence, requested_titles, optional):
    """Find explicitly linked document roles, their operands and the original clauses."""
    seen = set()
    for item in _comparisons(evidence, requested_titles, optional):
        key = (item['source_refs'][-1]['source_id'], tuple(map(label, item['fields'])),
               tuple(map(label, item['titles'])))
        if key not in seen:
            seen.add(key)
            yield item


def _single_key(peer, fields):
    """Disambiguate only by one approved identifier and a single independent record."""
    keys = [field for field in fields if _ID_FIELD.search(field)]
    if len(keys) != 1 or len(peer) != 1 or not peer[0].actual:
        return None
    rows = [row for row in peer[0].records if row.count(keys[0])]
    if len(rows) != 1:
        return None
    value = _number(rows[0], keys)
    if value and not _UNCERTAIN_VALUE.fullmatch(value) and not _UNKNOWN.fullmatch(value):
        return keys[0], value
    return None


def _other_case(row, key):
    if not key:
        return False
    name, expected = key
    value = _number(row, (name, '対象' + name, 'Related ' + name))
    return bool(value and value != expected and not _UNKNOWN.fullmatch(value)
                and not _UNCERTAIN_VALUE.fullmatch(value))


def _record(originals, fields, peer, day):
    refs = [source.passages[0] for source in originals if source.passages]
    if not originals:
        return 'missing_original', None, refs, None
    if len(originals) != 1:
        return 'multiple_originals', None, refs, None
    if not originals[0].actual:
        return 'unreadable_or_sample', None, refs, None
    records = originals[0].records
    rows = [row for row in records if any(row.count(field) for field in fields)]
    key = _single_key(peer, fields)
    # Select only from a single independent key. Preserve actual number
    # mismatches when there is no matching record.
    if len(rows) > 1 and key and any(_number(row, (key[0],)) == key[1] for row in rows):
        rows = [row for row in rows if not _other_case(row, key)]
    scoped = [row for row in records if not (
        len(rows)==1 and row is not rows[0] and _other_case(row,key))]
    selected = rows[0] if len(rows)==1 else None
    validity = assess(scoped,day=day)
    if validity.status != 'readable':
        return validity.status, selected, [*validity.refs,*refs], validity.day
    for row in scoped:
        if row.example:
            return 'record_unconfirmed', None, list(row.passages[:1]), validity.day
        for text, ref in row.notes:
            if text.endswith((':','=')) and label(text[:-1]) in set(map(label, fields)):
                return 'record_unconfirmed', None, [ref], validity.day
    if selected is None:
        return 'record_unconfirmed', None, refs, validity.day
    # Within one record, an explicit target alias cannot contradict its own ID.
    # Separate independent cases retained in the same file are handled above.
    for field in fields:
        if not _ID_FIELD.search(field):
            continue
        target_names = ('対象' + field, 'Related ' + field)
        if selected.count(*target_names):
            expected = _number(selected, (field,))
            linked = _number(selected, target_names)
            if not expected or linked != expected:
                locations = list(selected.values(*target_names, field).values())
                return 'record_unconfirmed', None, [*locations,*refs], validity.day
    return 'readable', selected, [*validity.refs,*refs], validity.day


def _read_field(record, field):
    if record is None or record.count(field) != 1:
        return None, None, [], 'value_unconfirmed'
    values = record.values(field)
    value, ref = next(iter(values.items()))
    if len(value) > 160 or _UNKNOWN.fullmatch(value) or _UNCERTAIN_VALUE.fullmatch(value):
        return value[:160], None, [ref], 'value_unconfirmed'
    if _calendar_field(field):
        day = calendar_fields.parse(value)
        return value, day.isoformat() if day else None, [ref], 'read' if day else 'invalid_date'
    if _MONEY_FIELD.search(field):
        amount = _money(value)
        return value, amount, [ref], 'read' if amount is not None else 'invalid_amount'
    if _ID_FIELD.search(field) and not _number(record, (field,)):
        return value, None, [ref], 'invalid_identifier'
    return value, normal(value), [ref], 'read'


def compare_originals(requirement, originals, *, day=None):
    """Compare all operands against the same single record of each actual original."""
    day = day or comparison_day()
    titles, fields = requirement['titles'], requirement['fields']
    sources = [group[0].source['version_hash'] for group in originals if len(group) == 1]
    duplicates = len(set(sources)) != len(sources)
    selected = [('same_original', None, [], None) if duplicates else _record(group, fields, originals[1-index],day)
                for index, group in enumerate(originals)]
    results = []
    for field in fields:
        operands, values, locations = [], [], list(requirement['source_refs'])
        for title, (document_status, record, refs, as_of) in zip(titles, selected, strict=True):
            value, comparable, evidence, value_status = _read_field(record, field)
            extra = {'validity_day':as_of} if as_of else {}
            if document_status != 'readable':
                if _ID_FIELD.search(field) and value_status == 'read':
                    extra['identified_key'] = value
                value, comparable, value_status = None, None, 'value_unconfirmed'
            evidence = [*refs,*evidence] if document_status != 'readable' else [*evidence,*refs]
            evidence = list({(ref['source_id'],ref['locator']):ref for ref in evidence}.values())
            operands.append({'title':title, 'value':value, 'document_status':document_status, 'value_status':value_status,
                             'source_refs':evidence, **extra})
            values.append(comparable)
        # Preserve source locators for both originals even when one document
        # contains many annotations. First include a blocker, then the terms.
        for idx in range(max([len(r['source_refs']) for r in operands], default=0)):
            locations.extend(r['source_refs'][idx] for r in operands if idx < len(r['source_refs']))
        status = 'unverified_key' if None in values else 'matched' if values[0] == values[1] else 'mismatch'
        results.append({'field':field, 'status':status, 'records':operands,
                        'source_refs':list({(ref['source_id'], ref['locator']):ref for ref in locations}.values())})
    return results


def identifier_checks(evidence, documents, requested_titles, optional, *, day=None):
    for requirement in comparison_requirements(evidence, requested_titles, optional):
        fields, titles, refs = requirement['fields'], requirement['titles'], requirement['source_refs']
        if not fields:
            yield None, titles, (), refs, 'unspecified_key', []
            continue
        if not titles:
            for field in fields:
                yield field, (), (), refs, 'unspecified_records', []
            continue
        rule_id = refs[-1]['source_id']
        originals = [[source for source in documents if source.source['source_id'] != rule_id and source.actual and source.headed((title,))]
                     for title in titles]
        for check in compare_originals(requirement, originals, day=day):
            values = [record['value'] if record['value_status'] == 'read' else None for record in check['records']]
            yield check['field'], titles, values, check['source_refs'], check['status'], check['records']
