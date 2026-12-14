"""Evidence gates for a *scoped* set of original-record blocks.

Evaluate status assertions independently of business field equality. Explicit
state fields use a closed vocabulary of clear states. Adverse assertions in
notes are independent of their field names. A negative or a conditional can
clear only its own clause, never a separate contradictory annotation.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re

from core import calendar_fields
from review_materials import label, normal


_JST = timezone(timedelta(hours=9))


def comparison_day():
    return datetime.now(_JST).date()


def valid_snapshot(review):
    return (review or {}).get('validity_day') in (None, comparison_day().isoformat())


# Record.fields keys have already been NFKC-normalized and punctuation stripped.
_STATE = re.compile(r'(?:状態|状況|ステータス|有効性|有効区分|有効性区分|処理区分|記録区分|(?:承認|審査|決裁|検収|検査|確認|審査判定|点検)結果|'
                    r'status|(?:inspection|acceptance|approval|review)(?:outcome|result)|validity|recordstate|applicationstate|documentstate|requeststate|^state)$')
_START = re.compile(r'(?:有効開始日|有効期間開始日|有効期限開始日|validfrom|validitystart(?:date)?)$')
_END = re.compile(r'(?:有効期限(?:日)?|有効終了日|有効期間終了日|有効期限終了日|'
                  r'validuntil|validthrough|expires(?:on)?|expiry(?:date)?|expiration(?:date)?|validityend(?:date)?)$')
_RANGE = re.compile(r'(?:有効期間|validityperiod|periodofvalidity)$')
_FLAG = re.compile(r'(?:取消し?|取り消し|キャンセル|失効|無効|取下げ|取り下げ|撤回|返金|'
                   r'取消済み?|取り消し済み?|取消フラグ|cancelled|canceled|revoked|refunded|void|voided|inactive)'
                   r'(?:の?有無|区分|フラグ|flag)?$')
_ACTIVE = re.compile(r'(?:有効(?:です)?|有効期間内|有効中|確定|通常|正常|正式|合格|適合|承認|完了|済み?|'
                     r'(?:決済|清算|精算|支払(?:い)?|承認|確認|発行|検収|受理|受領|受付|登録|処理|提出|検査|納品|交付|点検)'
                     r'(?:済み?|完了)|active|valid|current|final|settled|paid|completed?|confirmed|'
                     r'approved|accepted|received|passed|verified|processed|issued|submitted|recorded|registered)')
_JA_BAD = (r'取(?:り)?消(?:し|さ|せ|す)?|取(?:り)?下(?:げ|が)|キャンセル|失効|無効|'
           r'期限切れ?|有効期限超過|撤回|破棄|廃止|否決|却下|差(?:し)?戻(?:し|さ)|否認|'
           r'不合格|不適合|不承認|棄却|解約|返金|返戻|訂正前|欠番|凍結|停止中')
_EN_BAD = (r'void(?:ed)?|cancel(?:led|ed|lation)?|refunded|reversed|superseded|expired|revoked|'
           r'invalid(?:ated)?|withdrawn|inactive|rejected|declined|denied|annulled|rescinded|suspended')
_BAD = re.compile(rf'(?:{_JA_BAD})|\b(?:{_EN_BAD})\b|\bno longer (?:valid|active)\b|'
                  r'\bnot (?:valid|active|approved)\b|有効(?:では|じゃ|で)?(?:ない|ありません)|'
                  r'有効期限(?:を|が)?(?:過ぎ|経過|切れ)')
# Accept a negation only when the whole statement has a recognized subject,
# polarity and predicate. A separate annotation always remains effective.
_CLEAR = re.compile(
    r'(?:(?:この|本|当該|対象の?)?[一-龯ァ-ヶ]{0,20}(?:書|票|簿|件|申請|原本|取引|記録|明細|依頼|請求|契約)(?:は|が))?'
    r'(?:(?:取り?消し?|取り?下げ|失効|無効|撤回|キャンセル|返金|期限切れ)'
    r'(?:は?なし|は?無し|対象外|(?:の対象|済み?)?(?:では|で|は)(?:ない|ありません)|'
    r'(?:されて|されては|して|しては|になって|となって)(?:ない|いない|いません|おりません)|されず|されなかった)'
    r'|未(?:取消|失効))'
    rf'|(?:(?:this |the )?(?:form|document|record|application|request|invoice|receipt|transaction) )?'
    rf'(?:(?:is |was |has |had )?not (?:been )?(?:{_EN_BAD})|no (?:cancellation|refund|revocation))')
_UNCLEAR = re.compile(r'仮(?:登録|発行|承認|受付|申請|払|処理|確定|$)|予定|未完了|未確定|未決済|未承認|未処理|保留|'
                      r'(?:承認|確認|審査|決済|発行|訂正)待ち|審査中|処理中|確認中|要確認|未確認|'
                      r'\b(?:provisional|planned|draft|pending|on hold|unconfirmed|under review|unpaid)\b')
_HEDGE = re.compile(r'かもしれ|可能性|未確認|不明|予定|確認中|申請中|手続中|手続き中|疑い|[?？]|'
                    r'\b(?:might|maybe|possibly|pending|uncertain|unknown|unconfirmed|may be)\b')
_GUIDANCE = re.compile(
    rf'(?:(?:{_JA_BAD}|有効期限(?:を|が)?(?:過ぎ|経過|切れ))(?:の|した|する|された|た)?(?:場合|とき|際)(?:に)?は?.{{0,80}}'
    r'(?:連絡|確認|相談|報告|申請|提出|通知|依頼|ください|下さい|必要).*'
    rf'|(?:if|when) (?:the (?:request|document|application|form) is )?(?:{_EN_BAD})\b.{{0,80}}'
    r'\b(?:contact|notify|check|ask|please|resubmit|submit|inform)\b.*)')
# Parse labels without colons the same way as structured forms.
_LABEL_VALUE = re.compile(
    r'^((?:.{0,40}?)(?:状態|状況|ステータス|有効性|有効期限|有効開始日|有効終了日|有効期間|承認結果|検収結果|取消処理|返金処理|'
    r'status|state|validity|expiry(?: date)?|valid (?:until|through|from)|expires(?: on)?|expiration date))\s+(.+)$'
    r'|^((?:.{0,40}?)(?:有効期限|有効開始日|有効終了日|有効期間))は\s*(.+)$')
# The value of an adverse action is about that action, never the primary record.
_EVENT = re.compile(
    r'(?:取り?消し?|キャンセル|失効|無効|取り?下げ|撤回|返金|払(?:い)?戻(?:し)?|破棄|廃止|解約|却下|否認|差し?戻し)'
    r'(?:の|処理|手続き?|申請|実行|承認|状態|状況|ステータス|結果|区分|有無|フラグ)*$'
    r'|(?:cancell?ation|revocation|refund|withdrawal|reversal|rejection|voiding|invalidation|'
    r'cancelled|canceled|refunded|withdrawn|revoked|voided|void)(?:request|process|status|state|result|flag)*$')
_PENDING_ASSERTION = re.compile(
    r'^(?:未承認|未確認|失効済み?|承認待ち)の[一-龯ァ-ヶ]{1,20}(?:書|票|簿)(?:です)?$'
    r'|(?:申請|書類|依頼|記録|取引|原本|書|票|簿)(?:は|が)(?:まだ)?(?:保留|未承認|審査中|発行待ち|承認待ち|'
    r'承認されていません|期限を過ぎています)(?:です|である)?$'
    r'|\b(?:form|document|record|application|request|invoice|receipt) (?:is )?(?:pending|awaiting) (?:approval|review|verification)$')


_COMMENT = re.compile(r'(?:備考|注記|注意事項|補足|特記事項|メモ|摘要|コメント|notes?|comments?|remarks?|annotation)$')


def _note_field(text):
    text = normal(text).casefold()
    # A comment can itself contain a colon-labelled field. Preserve its locator.
    nested = re.fullmatch(r'([^:=]{1,40})\s*[:=]\s*(.*)', text)
    if nested:
        k = label(nested[1])
        if any(pattern.search(k) for pattern in (_START,_END,_RANGE,_STATE,_FLAG,_EVENT)):
            return k, nested[2]
    hit = _LABEL_VALUE.fullmatch(text)
    if hit:
        key = label(hit[1] or hit[3])
        value = hit[2] or hit[4]
        if (_START.search(key) or _END.search(key) or _RANGE.search(key)) and value.endswith(('。','.')):
            value = value[:-1]
        return key, value
    return None


_JP_SPACE = re.compile(r'(?<=[一-龯ぁ-んァ-ヶー])\s+(?=[一-龯ぁ-んァ-ヶー])')
_SEPARATORS = re.compile(r'[。.!！;；\n]|[、,](?!\d)')
_BLOCKING = {'validity_uncertain', 'record_inactive', 'validity_expired'}


@dataclass(frozen=True)
class Validity:
    status: str
    refs: tuple
    day: str | None = None


def _text(s):
    value = ' '.join(normal(s).casefold().split())
    return _JP_SPACE.sub('', value.strip('【】[]()<>〔〕 「」'))


def _assertion(value, *, structured):
    text = _text(value).rstrip('。.！!')
    if _ACTIVE.fullmatch(text) or _CLEAR.fullmatch(text):
        return None
    if not structured and _GUIDANCE.fullmatch(text) and len(_BAD.findall(text)) == 1:
        return None
    uncertain = structured
    for part in _SEPARATORS.split(text):
        clause = _text(part)
        if not clause or _CLEAR.fullmatch(clause):
            continue
        if _BAD.search(clause):
            if _HEDGE.search(clause) or re.search(r'ない|ません|なく|\b(?:not|never|no)\b', clause):
                uncertain = True
            else:
                return 'record_inactive'
        # A statement about a planned meeting does not revoke this record.
        if _UNCLEAR.fullmatch(clause) or _PENDING_ASSERTION.search(clause) or re.search(r'(?:申請|書類|依頼|記録|取引|原本)(?:は|が)(?:保留|未承認|審査中)',clause):
            uncertain = True
    return 'validity_uncertain' if uncertain else None


def _entry(key, value):
    # The existence of a recorded cancellation date needs validation even
    # when the original also says "active".
    if re.search(r'(?:取消し?|キャンセル|失効|無効|撤回|返金|取消済み?|取り消し|取消処理)(?:日時|日|年月日)$|'
                 r'(?:cancellation|void|revocation|withdrawal|refund)(?:date|on)$', key):
        if _text(value) in ('なし','無し','該当なし','none','n/a'):
            return None
        return 'validity_uncertain'
    if _START.search(key):
        return 'from'
    if _END.search(key):
        return 'through'
    if _RANGE.search(key):
        return 'period'
    if _FLAG.search(key) or _EVENT.search(key):
        flag = _text(value).strip('。.')
        if flag in ('なし','無し','該当なし','該当無し','無','いいえ','いいえ(無)','false','no','n','0','none','not applicable','n/a','未実施','未実行','not performed'):
            return None
        if flag in ('あり','有り','有','はい','true','yes','y','1','済','済み'):
            return 'record_inactive'
        if flag in ('完了','処理済み','処理済','完了済','completed','complete','processed'):
            return 'record_inactive'
        return 'validity_uncertain'
    return _assertion(value, structured=bool(_STATE.search(key)))


def _entries(row):
    # Use identical parsing for eligibility and day-bound cache invalidation.
    for key, entries in row.fields.items():
        for value, ref in entries:
            if _COMMENT.search(key):
                # Keep decimal separators and dates intact. Inspect each sentence
                # separately so a harmless instruction cannot clear a later denial.
                for part in re.split(r'[。\n;；]|(?<=[a-z0-9])\.\s+(?=[a-z])', value, flags=re.I):
                    if part.strip():
                        yield (*(_note_field(part) or ('', part)), ref)
            else:
                yield key, value, ref
    for text, ref in row.notes:
        match = _note_field(text)
        if match:
            yield (*match, ref)
            continue
        key = label(text.rstrip(':= '))
        if any(pattern.search(key) for pattern in (_STATE,_FLAG,_EVENT,_START,_END,_RANGE)):
            yield key, '', ref
        else:
            yield '', text, ref


def assess(rows, *, day=None):
    """A blocker on any in-scope row wins. Keep its exact original citation."""
    verdicts, dates, clear = [], {}, []
    today = day or comparison_day()

    def inspect(key, value, ref):
        state = _entry(key, value)
        if state in _BLOCKING:
            verdicts.append((state, ref))
        elif state:
            parts = [value] if state != 'period' else re.split(
                r'\s*(?:~|〜|から|\bto\b|\bthrough\b|\s[-–—]\s)\s*',value,flags=re.I)
            if state == 'period' and len(parts) != 2:
                verdicts.append(('validity_uncertain',ref))
                return
            for side, part in zip(('from','through') if state == 'period' else (state,),parts,strict=True):
                parsed = calendar_fields.parse(part.strip().rstrip('。.').removesuffix('です').removesuffix('まで'))
                dates.setdefault(side, []).append((parsed,ref))
        elif _STATE.search(key) or _FLAG.search(key) or _EVENT.search(key):
            clear.append(ref)

    for row in rows:
        if row.fragments:
            verdicts.extend(('validity_uncertain',ref) for ref in row.fragments[:2])
        for key, value, ref in _entries(row):
            inspect(key, value, ref)
    for side, entries in dates.items():
        values = {value for value,_ in entries}
        if None in values or len(values) != 1:
            verdicts.extend(('validity_uncertain', ref) for _,ref in entries)
        else:
            date = next(iter(values))
            if (side == 'from' and today < date) or (side == 'through' and today > date):
                verdicts.append(('validity_expired',entries[0][1]))
            else:
                clear.append(entries[0][1])
    status = verdicts[0][0] if verdicts else 'readable'
    refs = [ref for _, ref in verdicts] + clear
    refs = {(r['source_id'],r['locator']):r for r in refs}
    return Validity(status,tuple(refs.values())[:8],today.isoformat() if dates else None)


def has_period(row):
    return any(_START.search(k) or _END.search(k) or _RANGE.search(k)
               for k, _, _ in _entries(row))
