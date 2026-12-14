"""Bind approved field pairs to named originals and use the approved rule engine."""
from decimal import Decimal, InvalidOperation
import re

from action_disposition import disposition
from core import calendar_fields
from core.models import JTError
from fresh_check import assessment, case_input
from review_document_links import _ID_FIELD, _MONEY_FIELD, _calendar_field, _money
from review_materials import label, normal


# The existing bilingual entry workflow has Japanese input labels and English
# source headings. Keep that exact mapping explicit, never infer by list order.
_BILINGUAL_LABELS = {
    '入館申請書の申請番号': 'Entry request: application number',
    '本人確認票の申請番号': 'Identity form: application number',
    '入館申請書の依頼部署': 'Entry request: requesting department',
    '本人確認票の依頼部署': 'Identity form: requesting department',
}


def _role_field(definition, titles):
    name = normal(definition['label'])
    candidates = (name, _BILINGUAL_LABELS.get(name, ''))
    matches = []
    for candidate in candidates:
        for position, title in enumerate(titles):
            prefix = re.escape(normal(title))
            match = re.fullmatch(rf'{prefix}(?:の|\s*[:・/]\s*|\s+)(.+)', candidate, re.I)
            if match and label(match[1]):
                matches.append((position, match[1].strip()))
    return matches[0] if len(matches) == 1 else None


def approved_bindings(domain, requirements):
    """Only complete, unambiguous AND comparisons between two document roles."""
    if len(domain['rules']) != 1 or not requirements:
        return None
    rule = domain['rules'][0]
    if disposition(domain,rule['action_id']) not in ('HOLD','PROPOSE'):
        return None
    if rule['when']['any'] or not rule['when']['all'] or any(f['required'] for f in domain['state_fields']):
        return None
    if any(not action['terminal'] or action['effects'] for action in domain['actions']):
        return None
    if any(not item['titles'] or not item['fields'] for item in requirements):
        return None
    titles = requirements[0]['titles']
    if len(titles) != 2 or label(titles[0]) == label(titles[1]) or any(
            tuple(map(label, item['titles'])) != tuple(map(label, titles)) for item in requirements):
        return None
    inputs = {f['field_id']:f for f in domain['input_fields']}
    bound = set()
    fields = {}
    for term in rule['when']['all']:
        ids = (term['field_id'], term.get('rhs_field_id'))
        if term['operator'] != 'eq' or 'value' in term or not all(key in inputs for key in ids):
            return None
        left, right = (inputs[key] for key in ids)
        if left['type'] != right['type'] or left['type'] not in ('string','number'):
            return None
        roles = [_role_field(field, titles) for field in (left, right)]
        if None in roles or roles[0][0] == roles[1][0] or label(roles[0][1]) != label(roles[1][1]):
            return None
        name = roles[0][1]
        key = label(name)
        if key in fields or bound.intersection(ids):
            return None
        if (_ID_FIELD.search(name) or _calendar_field(name)) and left['type'] != 'string':
            return None
        fields[key] = {'field':name, 'ids':ids if roles[0][0] == 0 else ids[::-1], 'type':left['type']}
        bound.update(ids)

    if any(f['required'] and key not in bound for key,f in inputs.items()):
        return None
    # Never drop an extra operand established by the source procedure. An
    # approved pair can supply a missed operand only when cited in the original.
    names = {label(name) for item in requirements for name in item['fields']}
    cited = [label(ref['quote']) for ref in rule['source_refs']]
    if not names.issubset(fields) or any(not any(key in text for text in cited)
                                        for key in (*fields, *map(label,titles))):
        return None
    references = { (ref['source_id'],ref['locator']):ref
                   for item in requirements for ref in item['source_refs']}
    for ref in rule['source_refs']:
        references.setdefault((ref['source_id'],ref['locator']), ref)
    comparison = {'titles':titles, 'fields':[entry['field'] for entry in fields.values()],
                  'source_refs':list(references.values())}
    return comparison, list(fields.values())


def _key_values(checks):
    result = {}
    for check in checks:
        if _ID_FIELD.search(check['field']):
            values = {record['value'] for record in check['records'] if record['value_status'] == 'read'}
            # A blocked original can establish identity, never authorization.
            values.update(record['identified_key'] for record in check['records']
                          if record.get('identified_key') and record.get('document_status') in
                          ('record_inactive', 'validity_uncertain', 'validity_expired'))
            if values:
                result[label(check['field'])] = sorted(values)
    return result


def revision_keys(older, checks):
    """Retain known keys even through a revision with an unreadable original."""
    current = _key_values(checks)
    if not older:
        return current
    previous = older.get('case_keys')
    if previous is None:
        # Existing .50 records predate the explicit key snapshot.
        previous = _key_values(older['checks'])
    if not set(previous).issubset(label(check['field']) for check in checks if _ID_FIELD.search(check['field'])):
        raise JTError('CASE_KEY_MISMATCH',
                      'The case identifier field changed. Register a new case. / '
                      '案件番号の照合項目が変わっています。別の案件として登録してください。',409)
    keys = dict(previous)
    for key, values in current.items():
        shared = set(values).intersection(previous.get(key,values))
        if not shared:
            raise JTError('CASE_KEY_MISMATCH',
                          'The case identifier changed. Register a new case. / '
                          '案件番号が変わっています。別の案件として登録してください。',409)
        keys[key] = sorted(shared)
    return keys


def _typed_value(binding, value):
    name = binding['field']
    if _calendar_field(name):
        day = calendar_fields.parse(value)
        return day.isoformat() if day and binding['type'] == 'string' else None
    if _MONEY_FIELD.search(name):
        money = _money(value)
        if not money:
            return None
        currency, amount = money
        if binding['type'] == 'string':
            return f'{currency} {amount.normalize():f}'
    elif binding['type'] == 'string':
        return value
    else:
        if not re.fullmatch(r'-?[0-9]{1,18}(?:\.[0-9]{1,15})?', value):
            return None
        try:
            amount = Decimal(value)
        except InvalidOperation:
            return None
    if amount == amount.to_integral_value():
        return int(amount)
    numeric = float(amount)
    return numeric if Decimal(str(numeric)) == amount else None


def approved_result(domain, approval, sources, title, bindings, checks):
    facts = {field['field_id']:None for field in domain['input_fields']}
    for binding, check in zip(bindings, checks, strict=True):
        if check['status'] == 'unverified_key':
            return None
        for key, record in zip(binding['ids'], check['records'], strict=True):
            if record['value_status'] != 'read':
                return None
            value = _typed_value(binding,record['value'])
            if value is None:
                return None
            facts[key] = value
    initial = {field['field_id']:None for field in domain['state_fields']}
    case, _ = case_input(domain,{'facts':facts,'initial_state':initial},title)
    result = assessment(domain,case,approval,sources)
    # A scalar may lose details such as a currency. Never display a proposed
    # next step when the originals disagree even though their numbers match.
    if result['outcome'] == 'PROPOSE' and any(check['status'] != 'matched' for check in checks):
        return None
    return {key:result[key] for key in ('action_id','action_label','outcome','rule_ids')}
