"""Read literal fields from a single record block and keep their source locations."""
from dataclasses import dataclass
from pathlib import PurePath
import re
import unicodedata


_EXAMPLE = re.compile(r'記入例|様式見本|記載例|ひな形|雛形|^見本$|^サンプル$|^テンプレート$|'
                      r'\b(?:sample form|example only|blank template|specimen)\b', re.I)
_FIELD = re.compile(r'^([^:=：]{1,40}?)\s*[:=：]\s*(\S.*)$')
_PRINTED_NUMBER = re.compile(r'^(請求書番号|領収書番号|発注番号|案件番号|出荷番号|Invoice No\.?|Receipt No\.?|No\.)'
                             r'\s+([A-Za-z0-9][A-Za-z0-9._/-]{1,63})(?:\s.*)?$', re.I)
_CASE_HEADINGS = ('請求書', '領収書', '発注書', '注文書', '納品記録', '納品書', '検品記録', '検査記録', '支払明細',
                  '出荷指示書', '検査指示書', '検収記録', '案件票', 'カード明細', '決済記録',
                  'Invoice', 'Receipt', 'Purchase order', 'Inspection record', 'Payment record', 'Case record')


def normal(text):
    return unicodedata.normalize('NFKC', text).strip()


def label(text):
    return ''.join(char for char in normal(text).casefold() if char.isalnum())


def explained(source):
    return bool(source.get('human') or source['name'] == 'task-owner-explanation.txt')


def source_signatures(sources):
    from core.models import digest

    return {source['source_id']: digest([source['version_hash'], source['name'], source['mime'],
                                         explained(source), (source.get('local_media') or {}).get('digest')])
            for source in sources}


def same_source_snapshot(sources, signatures):
    sources = list(sources)
    return all(source is not None for source in sources) and source_signatures(sources) == signatures


@dataclass
class Record:
    fields: dict
    passages: tuple
    example: bool
    # Keep literal notes local to the record. A PDF passage can span several
    # unrelated records, so searching the whole passage would mix their states.
    notes: tuple = ()
    # Clipping a physical line can hide a trailing cancellation or turn a
    # partial field into a seemingly complete value. Preserve both locators.
    fragments: tuple = ()

    def values(self, *names):
        return {value: ref for name in names for value, ref in self.fields.get(label(name), ())}

    def count(self, *names):
        return sum(len(self.fields.get(key, ())) for key in {label(name) for name in names})


@dataclass
class Material:
    source: dict
    passages: tuple
    titles: frozenset
    records: tuple
    readable: bool
    example: bool

    @property
    def actual(self):
        return self.readable and not self.example and not explained(self.source)

    @property
    def rule_source(self):
        return self.readable and not self.example and not self.headed(_CASE_HEADINGS)

    @property
    def display_name(self):
        stem = re.sub(r'\s*\(\d+\)$', '', PurePath(self.source['name']).stem)
        return label(stem)

    def headed(self, names):
        return bool(self.titles.intersection(label(name) for name in names))


def _records(passages):
    fields, refs, example, notes, fragments = {}, [], False, [], []
    page = None
    for index, ref in enumerate(passages):
        text = normal(ref['quote'])
        current_page = ref['locator'].split('#', 1)[0] if 'page:' in ref['locator'] else None
        if current_page != page or not text:
            if refs:
                yield Record(fields, tuple(refs), example, tuple(notes), tuple(fragments))
            fields, refs, example, notes, fragments = {}, [], False, [], []
        page = current_page
        if not text:
            continue
        # Keep fields from different pages or from separate blocks apart. For a
        # PDF fragment ending mid-line, its partial row is not a typed record.
        original = ref['quote']
        lines = original.splitlines()
        origin = ref['locator'].split('#',1)[0]
        before = passages[index - 1] if index else None
        after = passages[index + 1] if index + 1 < len(passages) else None
        continued = (before and before['locator'].split('#',1)[0] == origin
                     and not before['quote'].endswith(('\n','\r')))
        incomplete = (after and after['locator'].split('#',1)[0] == origin
                      and not original.endswith(('\n','\r')))
        for line_no,row in enumerate(lines):
            if (continued and line_no == 0) or (incomplete and line_no == len(lines)-1):
                if not fragments or fragments[-1] is not ref:
                    fragments.append(ref)
                if not refs or refs[-1] is not ref:
                    refs.append(ref)
                continue
            row = normal(row)
            if not row:
                if refs:
                    yield Record(fields, tuple(refs), example, tuple(notes), tuple(fragments))
                fields, refs, example, notes, fragments = {}, [], False, [], []
                continue
            match = _FIELD.fullmatch(row) or _PRINTED_NUMBER.fullmatch(row)
            if match:
                fields.setdefault(label(match[1]), []).append((normal(match[2]), ref))
            else:
                notes.append((row, ref))
            example |= bool(_EXAMPLE.search(row))
            if not refs or refs[-1] is not ref:
                refs.append(ref)
    if refs:
        yield Record(fields, tuple(refs), example, tuple(notes), tuple(fragments))


def materials(resolver):
    unreadable = {page['source_id'] for page in resolver.unreadable_pdf_pages()}
    for source in sorted(resolver.sources.values(), key=lambda s: (s['name'].casefold(), s['source_id'])):
        sid = source['source_id']
        passages = tuple({'source_id': sid, 'locator': p['locator'], 'quote': p['text'],
                          'version_hash': source['version_hash']} for p in resolver.passages(source))
        headings = [normal(line) for ref in passages for line in ref['quote'].splitlines() if line.strip()][:3]
        readable = bool(headings) and source['mime'] in ('text/plain', 'application/pdf') and sid not in unreadable
        example = any(_EXAMPLE.search(line) for line in headings)
        yield Material(source, passages, frozenset(label(line) for line in headings),
                       tuple(_records(passages)) if readable else (), readable, example)
