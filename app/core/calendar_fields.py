"""Semantic calendar-day comparison. Preserve source strings in saved cases and receipts."""
import re
import unicodedata
from datetime import date

# Earlier approved expense fields explicitly specify this representation in prose.
_FORMAT = re.compile(r'(?:\bin YYYY-MM-DD format\.?$|^Calendar date \(YYYY-MM-DD\)(?:[.: ]|$)|^暦日[（(]YYYY-MM-DD[）)])', re.I)
_ISO = re.compile(r'([0-9]{4})-([0-9]{2})-([0-9]{2})')
_SLASH = re.compile(r'([0-9]{4})/([0-9]{1,2})/([0-9]{1,2})')
_JAPANESE = re.compile(r'([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日')
_UNDETERMINED = {'未定', '未確認', '未確定', '不明', '記載なし', 'unknown', 'tbd', 'pending'}
# The on-device generator uses the source field label as its description. Only
# whole, unambiguous field labels qualify; a title, an ID or prose about dates do not.
_DAY_LABELS = {
    '日付', '発行日', '請求日', '納品日', '検収日', '支払日', '申請日', '承認日', '宿泊日',
    'チェックアウト日', '承認した宿泊日', '承認したチェックアウト日', '検査完了日', '契約開始日', '契約終了日',
    'date', 'issue date', 'invoice date', 'payment date', 'delivery date', 'inspection date',
    'approval date', 'contract start date', 'contract end date', 'check-in date', 'check-out date',
}


def declared(field):
    if field['type'] != 'string':
        return False
    label = field.get('label', '').strip().casefold()
    return bool(_FORMAT.search(field.get('description', '')) or label in _DAY_LABELS)


def parse(value):
    if isinstance(value, str):
        text = unicodedata.normalize('NFKC', value).strip()
        for pattern in (_ISO, _SLASH, _JAPANESE):
            match = pattern.fullmatch(text)
            if match:
                try:
                    return date(*map(int, match.groups()))
                except ValueError:
                    break
    return None


def status(value):
    if value is None or (isinstance(value, str) and not value.strip()):
        return 'missing'
    if isinstance(value, str) and value.strip().casefold() in _UNDETERMINED:
        return 'undetermined'
    return 'invalid' if parse(value) is None else None


def compare(term, values, hold_rule):
    operator = term['operator']
    raw = values.get(term['field_id'])
    left = parse(raw)
    if operator == 'exists':
        # An invalid string must not authorize an exception for an absent field.
        if left is None and raw is not None and not hold_rule:
            return None
        return (left is None) if term['value'] is False else (left is not None)
    if left is None:
        return None
    if operator == 'in':
        choices = [parse(value) for value in term['value']]
        return None if None in choices else left in choices
    right = parse(values.get(term['rhs_field_id']) if 'rhs_field_id' in term else term['value'])
    if right is None:
        return None
    return {'eq': left == right, 'ne': left != right, 'gt': left > right,
            'gte': left >= right, 'lt': left < right, 'lte': left <= right}[operator]


def explanation(issues, fields):
    groups = {'missing': ('記載なし', 'missing'), 'undetermined': ('未確定', 'undetermined'),
              'invalid': ('無効または形式不明', 'invalid or ambiguous')}
    ja, en = [], []
    for field_id, issue in issues.items():
        label = fields[field_id]['label']
        ja.append(label + '（' + groups[issue][0] + '）')
        en.append(label + ' (' + groups[issue][1] + ')')
    return ('原本の日付を確認してください：' + '、'.join(ja) + '。 / Check the calendar date in the original: '
            + ', '.join(en) + '.')
