"""Compare explicit calculation rules before using them to close a question."""
from dataclasses import dataclass
from decimal import Decimal
from itertools import product
import re

from review_materials import explained, materials, normal


_PRORATION = re.compile(r'日割(?:り)?|按分|\bpro\s*-?\s*rat(?:e|ed|a|ion)\b', re.I)
_NO_PRORATION = re.compile(r'日割り?(?:計算)?[はを]?\s*(?:不要|行わない|行いません|適用しない|しない|しません)|'
                           r'\b(?:no proration|do not prorate|not prorated)\b', re.I)
_HYPOTHETICAL = re.compile(r'例[：:]|例えば|たとえば|例示|試算例|仮に|案として|でしょうか|ですか|しますか|すべきか|'
                           r'\b(?:for example|hypothetical|whether|could)\b', re.I)
# A reviewer may supply a method without repeating the word "proration".
# Require an affirmative instruction and an unambiguous contract anchor.
_METHOD_OPEN = re.compile(
    r'^(?:(?:document )?(?:the )?(?:(?:reviewer|operator)[’\x27]s )?'
    r'(?:method|calculation|formula|rule)\s*:\s*)?'
    r'(?:use|divide (?:the )?(?:monthly )?(?:fee|amount) by)'
    r' (?:the (?:number of )?)?(?:calendar|business|working) days\b', re.I)
_UNSETTLED = re.compile(r'\?|\b(?:not|never|instead of|don[’\x27]t|may (?:use|be|include|round)|might|perhaps|'
                        r'proposed|draft|example|unsure|uncertain|pending|undecided|or|unless|if)\b', re.I)
_SCOPES = (
    ('first', re.compile(r'(?:契約)?開始月|初月|\b(?:first|initial|starting) month\b', re.I)),
    ('last', re.compile(r'(?:契約)?終了月|最終月|\b(?:last|final|ending) month\b', re.I)),
)
_START = r'(?:初日|開始日)'
_END = r'(?:末日|終了日)'
_INCLUDE = r'(?:含め(?:る|ます)|含む)'
_EXCLUDE = r'(?:含め(?:ない|ません|ず)|含ま(?:ない|れない|ず)|除く|除外(?:する|します))'
_BOTH = _START + r'\s*(?:と|および|及び|、|・)\s*' + _END + r'(?:の両方|の双方|のいずれも)?(?:を|は)?\s*'
_COMPONENTS = (
    ('divisor', 'the divisor', '分母', (
        ('calendar', re.compile(r'暦日数|\bcalendar days\b', re.I)),
        ('business', re.compile(r'営業日数|\b(?:working|business) days\b', re.I)),
    )),
    ('days', 'the treatment of the start and end dates', '対象日数の数え方', (
        ('both', re.compile(_BOTH + _INCLUDE +
                            r'|\b(?:inclusive|inclusively|includ(?:e|ing) both '
                            r'(?:dates|endpoints|end points|(?:the )?start and end dates))\b', re.I)),
        ('end_only', re.compile(_START + r'.{0,8}' + _EXCLUDE + r'.{0,22}' + _END + r'.{0,8}' + _INCLUDE +
                                r'|\bexclude the start date\b', re.I)),
        ('start_only', re.compile(_START + r'.{0,8}' + _INCLUDE + r'.{0,22}' + _END + r'.{0,8}' + _EXCLUDE +
                                  r'|\bexclude the end date\b', re.I)),
        ('neither', re.compile(_BOTH + _EXCLUDE +
                               r'|\b(?:exclusive|exclusively|exclud(?:e|ing) both (?:dates|endpoints|end points))\b', re.I)),
    )),
    ('rounding', 'the rounding rule', '端数の扱い', (
        ('down', re.compile(r'切り?捨て(?!ない|ません)|\bround(?:ed|ing)?\s+down\b', re.I)),
        ('up', re.compile(r'切り?上げ(?!ない|ません)|\bround(?:ed|ing)?\s+up\b', re.I)),
        ('nearest', re.compile(r'四捨五入(?!しない|しません)|\bround(?:ed|ing)?\s+to the nearest\b', re.I)),
    )),
)
_UNIT = re.compile(r'(?P<amount>[0-9]{1,9}(?:\.[0-9]{1,6})?)\s*円未満|'
                   r'\bround(?:ed|ing)?\s+(?:(?:down|up)\s+(?:to\s+)?(?:the nearest\s+)?|to the nearest\s+)'
                   r'(?:(?P<units>[1-9][0-9]{0,8})\s*|(?:a\s+whole|one(?:\s+whole)?|whole)\s+)'
                   r'(?P<currency>cent|yen)s?\b', re.I)
_CONTINUATION = re.compile(r'^(?:請求対象(?:期間|日数)|対象(?:期間|日数|月)|初日|開始日|分母|端数|[0-9.]+円未満|'
                           r'(?:count|include|exclude|divide|round)\b|the (?:billing period|divisor|rounding rule)\b)', re.I)


@dataclass
class Clause:
    source_id: str
    note: bool
    contract_id: str | None
    scope: str
    enabled: bool
    ref: dict
    parts: dict


def _clauses(document, *, allow_method=False):
    if not document.rule_source:
        return
    # Do not inherit the scope of another paragraph or another document.
    sentences = []
    explicit_scope = ''
    contract_ids = {value for record in document.records for value in record.values('契約番号', 'Contract number')
                    if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{1,63}', value)}
    contract_id = next(iter(contract_ids)) if len(contract_ids) == 1 else None
    for passage in document.passages:
        if not passage['quote'].strip():
            sentences.append(('', passage))
            continue
        sentences.extend((normal(line), passage) for line in re.split(r'[。！？\n]|(?<=\w)\.(?:\s+|$)', passage['quote']) if line.strip())
    for index, (sentence, ref) in enumerate(sentences):
        if not sentence:
            explicit_scope = ''
        implicit = not _PRORATION.search(sentence)
        if implicit and not (allow_method and len(contract_ids) <= 1 and _METHOD_OPEN.match(sentence)):
            continue
        if _HYPOTHETICAL.search(sentence):
            continue
        named = {key for key, pattern in _SCOPES if pattern.search(sentence)}
        if named:
            explicit_scope = next(iter(named)) if len(named) == 1 else ''
        enabled = not bool(_NO_PRORATION.search(sentence))
        method = [(sentence, ref)]
        if enabled:
            for following, location in sentences[index + 1:index + 4]:
                if not _CONTINUATION.search(following) or _HYPOTHETICAL.search(following) or _PRORATION.search(following):
                    break
                method.append((following, location))
        parts = {}
        if enabled:
            if any(_UNSETTLED.search(line) for line, _ in method):
                # Keep the underlying rule open. Do not take guessed or
                # negated calculation details as the reviewer's answer.
                if not implicit:
                    yield Clause(document.source['source_id'], explained(document.source), contract_id,
                                 explicit_scope, True, ref, {})
                continue
            precision = {}
            for component, _, _, alternatives in _COMPONENTS:
                values = {}
                for line, where in method:
                    for value, pattern in alternatives:
                        if pattern.search(line):
                            values[value] = where
                            if component == 'rounding':
                                for match in _UNIT.finditer(line):
                                    amount = Decimal(match['amount'] or match['units'] or '1')
                                    unit = (match['currency'] or 'yen').casefold()
                                    precision[amount, unit] = where
                if values:
                    parts[component] = values
            if precision:
                parts['rounding_unit'] = precision
        if implicit and not {'divisor', 'days', 'rounding'} <= parts.keys():
            continue
        yield Clause(document.source['source_id'], explained(document.source), contract_id, explicit_scope, enabled, ref, parts)


def _refs(*selections):
    return list({(ref['source_id'], ref['locator']): ref for ref in selections}.values())


def proration(documents):
    """Return contradictory passages and each explicit rule's unsupported parts."""
    documents = list(documents)
    clauses = [clause for doc in documents if not explained(doc.source) for clause in _clauses(doc)]
    # An operator's stand-alone method cannot create a proration requirement
    # or choose between several contracts or billing periods.
    single_anchor = (len({(c.source_id, c.scope) for c in clauses}) == 1
                     and all(c.enabled for c in clauses))
    for doc in documents:
        if explained(doc.source):
            clauses.extend(_clauses(doc, allow_method=single_anchor))
    conflicts = {}
    terms = [(key, en, ja) for key, en, ja, _ in _COMPONENTS] + [
        ('rounding_unit', 'the rounding unit', '端数処理の単位')]
    contract_ids = dict.fromkeys(item.contract_id for item in clauses)
    periods = dict.fromkeys(item.scope for item in clauses)
    for contract, period in product(contract_ids, periods):
        scope = (contract, period)
        enabled, components = {}, {}
        for item in clauses:
            if item.contract_id not in (None, contract) or item.scope not in ('', period):
                continue
            enabled[item.enabled] = item.ref
            for key, values in item.parts.items():
                components.setdefault(key, {}).update(values)
        if len(enabled) > 1:
            conflicts[scope, 'proration'] = ('whether proration applies', '日割りの適用有無', _refs(*enabled.values()))
        for key, en, ja in terms:
            values = components.get(key, {})
            if len(values) > 1:
                conflicts[scope, key] = (en, ja, _refs(*values.values()))
    if conflicts:
        unique = {(ja, frozenset((ref['source_id'], ref['locator']) for ref in refs)): (en, ja, refs)
                  for en, ja, refs in conflicts.values()}
        return list(unique.values()), []

    missing = []
    anchored = [clause for clause in clauses if clause.enabled and not clause.note]
    primary = anchored or [clause for clause in clauses if clause.enabled]
    for source_id, scope in dict.fromkeys((item.source_id, item.scope) for item in primary):
        rule = [item for item in primary if (item.source_id, item.scope) == (source_id, scope)]
        supports = {key for item in rule for key in item.parts}
        # An explanation can complete gaps if the explicit rule has one
        # unambiguous scope. It cannot displace a conflicting original.
        if len({(item.source_id, item.scope) for item in anchored}) == 1:
            for item in clauses:
                contract_id = rule[0].contract_id
                if (item.note and item.enabled and (not item.scope or item.scope == scope)
                        and (not item.contract_id or item.contract_id == contract_id)):
                    supports.update(item.parts)
        unknown = [(en, ja) for key, en, ja, _ in _COMPONENTS if key not in supports]
        if 'rounding' in supports and 'rounding_unit' not in supports:
            unknown.append(('the rounding unit', '端数処理の単位'))
        if unknown:
            missing.append((unknown, rule[0].ref))
    return [], missing
