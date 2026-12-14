"""Declarative contracts and deterministic execution; no business-name branches."""
import copy
import hashlib
import json
import math
from pathlib import Path
from jsonschema import Draft202012Validator
from core import calendar_fields

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = json.loads((ROOT / 'contracts/jt_contracts.schema.json').read_text())

class JTError(Exception):
    def __init__(self, code, message, status=400, retryable=False):
        self.code, self.message, self.status, self.retryable = code, message, status, retryable
        super().__init__(message)

def digest(value):
    raw = value if isinstance(value, bytes) else json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()

def check(name, value):
    schema = {'$ref': '#/$defs/' + name, '$defs': CONTRACT['$defs']}
    errors = sorted(Draft202012Validator(schema).iter_errors(value), key=lambda e: str(e.path))
    if errors:
        e = errors[0]
        raise JTError('INVALID_INPUT', f'{name}.{list(e.path)}: {e.message}')
    if name == 'Observation':
        if value['status'] == 'UNRESOLVED':
            if value['value'] is not None:
                raise JTError('INVALID_INPUT', 'An unresolved observation must keep its value null.')
        elif not value['source_refs']:
            raise JTError('INVALID_INPUT', 'Observed and inferred observations require a source reference.')
    return value

def scalar_ok(value, kind):
    if value is None:
        return True
    return {'string': lambda: isinstance(value, str), 'number': lambda: type(value) in (int, float) and math.isfinite(value), 'boolean': lambda: type(value) is bool}[kind]()

def validate_condition(condition, fields):
    field = fields.get(condition['field_id'])
    if not field:
        raise JTError('INVALID_INPUT', 'Add and approve the new field before using it in a rule.')
    op = condition['operator']
    if 'rhs_field_id' in condition:
        rhs = fields.get(condition['rhs_field_id'])
        if not rhs:
            raise JTError('INVALID_INPUT', 'The compared field must be declared and approved.')
        if op not in ('eq', 'ne', 'gt', 'gte', 'lt', 'lte'):
            raise JTError('INVALID_INPUT', 'Field comparisons support equality or numeric ordering only.')
        if rhs['type'] != field['type'] or op in ('gt', 'gte', 'lt', 'lte') and field['type'] != 'number':
            raise JTError('INVALID_INPUT', 'Compared fields require matching types; ordered comparisons require numbers.')
        return
    value = condition['value']
    if op == 'exists' and value is not None and type(value) is not bool:
        raise JTError('INVALID_INPUT', 'Exists requires true for presence or false for absence; null retains the legacy presence check.')
    if op in ('gt', 'gte', 'lt', 'lte') and (field['type'] != 'number' or value is None or not scalar_ok(value, 'number')):
        raise JTError('INVALID_INPUT', 'Ordered comparisons require numbers.')
    if op == 'in' and (not isinstance(value, list) or not value or any(v is None or not scalar_ok(v, field['type']) for v in value)):
        raise JTError('INVALID_INPUT', 'Membership requires a nonempty list of typed scalar values.')
    if op in ('eq', 'ne') and (value is None or not scalar_ok(value, field['type'])):
        raise JTError('INVALID_INPUT', 'Use exists for missing values; comparisons require a typed value.')

def validate_domain(domain, source_check=None):
    check('DomainSpec', domain)
    from default_handoff import validate as validate_default_handoff
    validate_default_handoff(domain,source_check)
    fields = domain['input_fields'] + domain['state_fields']
    if len(fields) > 60 or len(domain['rules']) > 100 or len(domain['actions']) > 20:
        raise JTError('INVALID_INPUT', 'Maximum: 60 fields, 100 rules and 20 actions.')
    field_map = {f['field_id']: f for f in fields}
    actions = {a['action_id']: a for a in domain['actions']}
    if len(field_map) != len(fields) or len(actions) != len(domain['actions']) or len({r['rule_id'] for r in domain['rules']}) != len(domain['rules']):
        raise JTError('INVALID_INPUT', 'Identifiers must be unique, including input and state fields.')
    if domain['default_action_id'] not in actions:
        raise JTError('INVALID_INPUT', 'The hold action is not defined.')
    if actions[domain['default_action_id']].get('disposition','HOLD')!='HOLD':
        raise JTError('INVALID_INPUT','The default action must wait for human review.')
    state_fields = {f['field_id']: f for f in domain['state_fields']}
    for action in actions.values():
        for effect in action['effects']:
            if effect['field_id'] not in state_fields or not scalar_ok(effect['value'], state_fields[effect['field_id']]['type']):
                raise JTError('INVALID_INPUT', 'An effect refers to an unknown or incorrectly typed state field.')
    identical = {}
    for rule in domain['rules']:
        if rule['action_id'] not in actions or not (rule['when']['all'] or rule['when']['any']):
            error = JTError('INVALID_INPUT', 'Every rule needs conditions and a declared action.')
            error.rule_shape_issue = 'undeclared_action' if rule['action_id'] not in actions else 'empty_conditions'
            error.rejected_rule_id = rule['rule_id']
            error.rejected_action_id = rule['action_id']
            raise error
        for condition in rule['when']['all'] + rule['when']['any']:
            validate_condition(condition, field_map)
        signature = digest([rule['priority'], rule['when']])
        if signature in identical and identical[signature] != rule['action_id']:
            raise JTError('RULE_CONFLICT', 'Identical rules at the same priority prescribe different actions.', 422)
        identical[signature] = rule['action_id']
        from recorded_followup import FIELDS, linked
        for followup_field in FIELDS:
            if followup_field in rule and not linked(rule[followup_field], rule['source_refs']):
                raise JTError('INVALID_INPUT', 'A follow-up step or responsible party must appear verbatim in a cited passage.')
        for source in rule['source_refs']:
            if domain['source_hashes'].get(source['source_id']) != source['version_hash']:
                raise JTError('INVALID_INPUT', 'Rule evidence does not match the source version.')
            if source_check:
                source_check(source)
    return domain

def validate_case(case, domain):
    check('Case', case)
    if case['domain_id'] != domain['domain_id']:
        raise JTError('INVALID_INPUT', 'Case and workflow identifiers differ.')
    for container, definitions in [('facts', domain['input_fields']), ('initial_state', domain['state_fields'])]:
        values = case[container]
        allowed = {f['field_id'] for f in definitions}
        if set(values) - allowed:
            raise JTError('INVALID_INPUT', 'Unknown case field.')
        for f in definitions:
            if f['required'] and f['field_id'] not in values:
                raise JTError('INVALID_INPUT', 'Missing key: ' + f['field_id'])
            if not scalar_ok(values.get(f['field_id']), f['type']):
                raise JTError('INVALID_INPUT', 'Incorrect type: ' + f['field_id'])

def compare(c, values):
    a, op = values.get(c['field_id']), c['operator']
    if 'rhs_field_id' in c:
        if 'value' in c or op not in ('eq', 'ne', 'gt', 'gte', 'lt', 'lte'):
            raise JTError('INVALID_INPUT', 'Invalid field comparison.')
        b = values.get(c['rhs_field_id'])
        if a is None or b is None:
            return None
        numeric = type(a) in (int, float) and type(b) in (int, float)
        same_scalar = type(a) is type(b) and type(a) in (str, bool)
        if not (numeric or same_scalar) or numeric and (not math.isfinite(a) or not math.isfinite(b)):
            return None
    else:
        b = c['value']
    if op == 'exists':
        if b is not None and type(b) is not bool:
            raise JTError('INVALID_INPUT', 'Exists requires a boolean or legacy null.')
        return a is None if b is False else a is not None
    if a is None:
        return None
    if op in ('gt', 'gte', 'lt', 'lte'):
        if type(a) not in (int, float) or type(b) not in (int, float):
            return None
        return {'gt': a > b, 'gte': a >= b, 'lt': a < b, 'lte': a <= b}[op]
    same = (type(a) is type(b) or type(a) in (int, float) and type(b) in (int, float))
    if op == 'eq': return same and a == b
    if op == 'ne': return not (same and a == b)
    if op == 'in': return any(compare({'field_id': c['field_id'], 'operator': 'eq', 'value': x}, values) for x in b)
    raise JTError('INVALID_INPUT', 'Unknown comparison.')

def and3(values):
    return False if False in values else None if None in values else True

def or3(values):
    return True if True in values else None if None in values else False

def condition_value(term, values, dates, hold_rule):
    if term['field_id'] in dates or term.get('rhs_field_id') in dates:
        return calendar_fields.compare(term, values, hold_rule)
    return compare(term, values)


def evaluate(expression, values, dates=(), hold_rule=False):
    def test(term):
        return condition_value(term, values, dates, hold_rule)
    return and3([and3([test(c) for c in expression['all']]),
                 or3([test(c) for c in expression['any']]) if expression['any'] else True])


def blocking_dates(rule, dates, values, hold_rule):
    """Unresolved dates in a decisive group; ignore an alternative already satisfied."""
    issues = {}
    for group, combine in (('all', and3), ('any', or3)):
        terms = rule['when'][group]
        states = [condition_value(term, values, dates, hold_rule) for term in terms]
        if combine(states) is not None:
            continue
        for term, state in zip(terms, states):
            operands = (term['field_id'], term.get('rhs_field_id'))
            if state is not None or not dates.intersection(operands):
                continue
            for key in filter(None, operands):
                issue = calendar_fields.status(values.get(key))
                if issue:
                    issues[key] = issue
    return issues


def permitted(domain, values, *, diagnostics=None):
    """UNKNOWN at the current priority cannot fall through to a lower permission."""
    field_map = {f['field_id']: f for f in domain['input_fields'] + domain['state_fields']}
    dates = {key for key, field in field_map.items() if calendar_fields.declared(field)}
    holds = {a['action_id'] for a in domain.get('actions', ()) if a.get('disposition') == 'HOLD'}
    holds.add(domain['default_action_id'])
    for rule in domain['rules']:
        for condition in rule['when']['all'] + rule['when']['any']:
            if 'rhs_field_id' in condition:
                for field_id in (condition['field_id'], condition['rhs_field_id']):
                    field = field_map.get(field_id)
                    if not field or not scalar_ok(values.get(field_id), field['type']):
                        return domain['default_action_id'], [], 'A compared field is invalid; human clarification is required.'
    for priority in sorted({r['priority'] for r in domain['rules']}):
        matches = [(r, evaluate(r['when'], values, dates, r['action_id'] in holds))
                   for r in domain['rules'] if r['priority'] == priority]
        unknown = [rule for rule, result in matches if result is None]
        if unknown:
            issues, blocking = {}, []
            for rule in unknown:
                fields = blocking_dates(rule, dates, values, rule['action_id'] in holds)
                if fields:
                    issues.update(fields)
                    blocking.append(rule)
            if issues:
                if diagnostics is not None:
                    diagnostics.update(dates=issues, rules=blocking)
                return domain['default_action_id'], [], calendar_fields.explanation(issues, field_map)
            return domain['default_action_id'], [], 'Evidence is incomplete at this priority.'
        accepted = [r for r, result in matches if result is True]
        if len({r['action_id'] for r in accepted}) > 1:
            return domain['default_action_id'], [], 'Conflicting rules require a human decision.'
        if accepted:
            if diagnostics is not None and accepted[0]['action_id'] in holds:
                # Only an explicit absence condition that actually matched justifies this reason.
                date_holds = {}
                for rule in accepted:
                    for term in rule['when']['all'] + rule['when']['any']:
                        key = term['field_id']
                        if key in dates and term['operator'] == 'exists' and term['value'] is False:
                            issue = calendar_fields.status(values.get(key))
                            if issue:
                                date_holds[key] = issue
                if date_holds:
                    diagnostics['dates'] = date_holds
            return accepted[0]['action_id'], [r['rule_id'] for r in accepted], 'Approved conditions match.'
    return domain['default_action_id'], [], 'No approved condition permits completion.'

def execute(domain, case, state, decision, enforce_rules=True):
    check('Decision', decision)
    if decision['case_id'] != case['case_id']:
        raise JTError('INVALID_INPUT', 'Model returned a different case identifier.')
    actions = {a['action_id']: a for a in domain['actions']}
    if decision['action_id'] not in actions:
        raise JTError('INVALID_INPUT', 'Model requested an undeclared action.')
    result = copy.deepcopy(decision)
    from action_disposition import declared_action
    action=actions[result['action_id']]
    intent=declared_action(action,domain['default_action_id'])
    if intent=='HOLD':
        # Preserve this named review queue and its verified rule; a default hold is distinct.
        result['outcome']='HOLD'
    elif result['outcome']=='HOLD':
        # A model that defers a proceeding/legacy action does not gain permission to perform it.
        result.update(outcome='HOLD',action_id=domain['default_action_id'])
    if enforce_rules and result['action_id'] != domain['default_action_id']:
        allowed, rules, reason = permitted(domain, {**case['facts'], **state})
        if result['action_id'] != allowed or not result['rule_ids'] or not set(result['rule_ids']).issubset(set(rules)):
            result.update(outcome='HOLD', action_id=domain['default_action_id'], rule_ids=[], explanation=reason + ' Proposed operation was held.')
    action = actions[result['action_id']]
    after = copy.deepcopy(state)
    for effect in action['effects']:
        after[effect['field_id']] = effect['value']
    return result, after, action['terminal'] or result['outcome'] == 'HOLD'

def score(case, decision, state, expected, completed=True):
    if expected is None:
        return {'labelled': False, 'correct': None, 'correct_completion': None, 'critical_error': None}
    correct = completed and decision.get('action_id') == expected['expected_action_id'] and state == expected['expected_state']
    return {'labelled': True, 'correct': correct, 'correct_completion': correct and decision.get('outcome') != 'HOLD', 'critical_error': decision.get('action_id') in expected['critical_wrong_actions']}
