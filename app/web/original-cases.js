'use strict';

window.JTOriginalCases = (() => {
  const element = id => document.getElementById('original-case-' + id);
  const panel = document.getElementById('original-cases');
  const statusNode = document.getElementById('original-cases-status');
  const form = element('form');
  const left = element('left'), right = element('right');
  const ja = (english, japanese) => document.documentElement.lang === 'ja' ? japanese : english;
  const esc = value => escapeText(value);
  const url = () => '/workspaces/' + encodeURIComponent(ws.workspace_id) + '/original-cases';
  const resultPath = (caseId, revision) => url() + '/' + encodeURIComponent(caseId) + '/' + revision;
  const currentKey = () => ws?.domain && !recorded ? [ws.workspace_id,ws.version,ws.status,ws.frozen].join('/') : '';
  const resultLabel = status => status === 'matched' ? ja('Originals match', '原本照合一致') : ja('Needs review','確認待ち');
  const number = value => Number.isSafeInteger(value) && value >= 0 ? value : 0;
  let key = '', epoch = 0, selected = null, latest = null;
  let cases = [], plan = null, next = null, pending = false, operation = null;

  function message(text, isError = false) {
    statusNode.textContent = text;
    statusNode.classList.toggle('error',isError);
  }

  // Historical decisions remain in their immutable receipt. Never present them
  // as a current handoff after a policy update, amendment, or validity day change.
  const japanDay = () => new Date(Date.now() + 9 * 3600000).toISOString().slice(0, 10);
  function stale(record) {
    return !plan || plan.id !== record.plan_hash || Boolean(record.validity_day &&
      record.validity_day !== japanDay());
  }
  function caption(record) {
    return stale(record) ? ja('Recheck required', '再照合が必要') : resultLabel(record.status);
  }
  function relabel() {
    document.getElementById('original-cases-title').textContent = ja('Check case originals','案件の原本を照合');
    element('name-label').textContent = ja('Case title','案件名');
    element('person-label').textContent = ja('Checked by','確認担当者名');
    element('person').autocomplete = 'name';
    element('left-label').textContent = plan?.titles[0] || '';
    element('right-label').textContent = plan?.titles[1] || '';
    element('submit').textContent = latest && stale(latest) && !left.files.length && !right.files.length ?
      ja('Recheck saved originals', '保存済みの原本を再照合') : latest ? ja('Save and check the replacement','差し替えた原本を照合') :
      ja('Save and check originals','原本を登録して照合');
    element('new').textContent = ja('Start another case','次の案件を登録');
    element('more').textContent = ja('Load earlier cases','以前の案件を表示');
    document.getElementById('original-cases-plan').innerHTML = plan ?
      '<p>' + ja('Approved version ', '承認版 ') + esc(plan.version) + ' · ' + esc(plan.fields.join(ja(', ', '、'))) +
      '</p>' + sourceReferences(plan.source_refs, ws.sources) : '';
    render();
  }

  function sync() {
    const nextKey = currentKey();
    if (key === nextKey) return;
    key = nextKey;
    ++epoch;
    pending = false;
    plan = next = latest = selected = operation = null;
    cases = [];
    form.reset();
    form.inert=false;
    message('');
    panel.hidden = !key;
    relabel();
    if (key && activeTab === 'fresh-checks') open();
  }

  function documentLabel(record) {
    const states = {
      missing_original: ja('Original missing','原本未提出'),
      multiple_originals: ja('Multiple originals','原本が複数'),
      unreadable_or_sample: ja('Unreadable or sample','未読取・記入例'),
      record_inactive: ja('Original cancelled or no longer valid','原本は取消済み・無効'),
      validity_uncertain: ja('Confirm validity of the original','原本の有効性を要確認'),
      validity_expired: ja('Check date outside validity period','照合日が有効期間外'),
      record_unconfirmed: ja('Record unclear','対象記録を特定できない'),
      same_original: ja('Same original used twice','同一原本の重複'),
      unexpected_document: ja('Different document type','指定と異なる種類の原本')
    };
    if (record.document_status !== 'readable') return states[record.document_status] || ja('Unreadable','確認できない');
    if (record.value_status === 'invalid_date') return ja('Invalid date','無効な日付');
    if (record.value_status === 'invalid_identifier') return ja('Invalid identifier','無効な番号');
    if (record.value_status === 'invalid_amount') return ja('Amount or currency unclear','金額・通貨を確認できない');
    return record.value_status === 'read' ? record.value : ja('Value unclear','値を確認できない');
  }

  function render() {
    form.hidden = !plan || Boolean(selected && selected.revision !== latest?.revision);
    element('new').hidden = !plan || !latest;
    element('submit').disabled = pending;
    element('more').hidden = next === null;
    element('more').disabled = pending;
    element('list').innerHTML = cases.map(row => '<button type="button" class="secondary" data-original-case="' + esc(row.case_id) +
      '" data-revision="' + esc(row.revision) + '">' + esc(row.title) + ' · ' + esc(caption(row)) + '</button>').join('');
    if (!selected) {
      element('result').replaceChildren();
      return;
    }
    const record = selected;
    const previous = stale(record) || record.revision !== latest?.revision;
    const docs = record.originals.map((source,index) => source ?
      '<li><a href="/api/v1' + esc(resultPath(record.case_id,record.revision)) + '/originals/' + index + '">' +
      esc(source.name) + '</a></li>' : '').join('');
    const procedure = (record.policy_sources || []).map((source,index) =>
      '<li><a href="/api/v1' + esc(resultPath(record.case_id,record.revision)) + '/procedure/' + index + '">' +
      esc(source.name) + '</a></li>').join('');
    const checks = record.checks.map(check => {
      const headline = check.status === 'mismatch' ? ja('Mismatch','不一致') :
        check.status === 'matched' ? ja('Match','一致') : ja('Unconfirmed','未確認');
      return '<li><strong>' + esc(check.field) + ' · ' + esc(headline) + '</strong><ul>' +
        check.records.map(item => '<li>' + esc(item.title) + ' · ' + esc(documentLabel(item)) + '</li>').join('') +
        '</ul>' + sourceReferences(check.source_refs,[...record.originals.filter(Boolean),...record.policy_sources]) + '</li>';
    }).join('');
    const back = record.revision < latest?.revision ? '<button type="button" class="secondary" data-original-revision="' +
      esc(latest.revision) + '">' + ja('Latest revision','最新の記録') + '</button>' : '';
    const earlier = record.revision > 1 ? '<button type="button" class="secondary" data-original-revision="' +
      esc(record.revision-1) + '">' + ja('Previous revision','差し替え前の記録') + '</button>' : '';
    element('result').innerHTML = '<article class="record-summary"><h4>' + esc(record.title) + ' · ' +
      esc(previous ? ja('Historical record', '過去の照合記録') : resultLabel(record.status)) + '</h4><p>' + esc(ja('Original revision ','原本の版 ') + record.revision +
      ja(' · Approval v',' · 承認版 ') + record.approval_version + ' · ' + record.reviewer_name) + '</p>' +
      (previous ? '<p>' + ja('This is a past result. Check the latest originals under the current conditions before routing.',
        '当時の照合結果です。回付前に最新の原本を現在の条件で再照合してください。') + '</p>' +
        '<details><summary>' + ja('Result at the time','当時の記録を確認') + '</summary><p>' +
        esc(resultLabel(record.status)) + ' ' + esc(record.decision?.action_label || '') + '</p></details>' : '') +
      (record.validity_day ? '<p>' + ja('Checked on (Japan time) ', '有効性の照合日（日本時間）') + esc(record.validity_day) + '</p>' : '') +
      (!previous && record.decision?.action_label ? '<p><strong>' + ja('Next step under the approved rules', '承認済みの条件に基づく次の対応') +
        '</strong>　' + esc(record.decision.action_label) + '</p>' : '') +
      (!previous && record.status === 'matched' ? '<p>' + ja('The responsible person makes the final decision after checking the originals.',
        '最終判断は、原本を確認した責任者が行います。') + '</p>' : '') +
      '<ul>' + docs + procedure + '</ul><ul>' + checks + '</ul>' + earlier + back + '</article>';
  }

  async function open(offset = 0) {
    if (!currentKey() || !panel || pending) return;
    if (key !== currentKey()) { sync(); return; }
    const stamp = ++epoch;
    pending = true;
    render();
    try {
      const value = await api(url() + '?offset=' + number(offset),null,'GET');
      if (stamp !== epoch) return;
      plan = value.plan;
      next = value.next_offset;
      cases = offset ? [...cases,...value.cases.filter(item => !cases.some(c => c.case_id===item.case_id))] : value.cases;
      panel.hidden = false;
      message(plan ? '' : (cases.length ? ja('Open the previous results. To compare new originals, review how each approved field is linked to the two documents.',
        '過去の照合結果を開けます。新規照合には、承認した各項目と2種類の原本との対応を確認してください。') : ja('Use this with approved instructions naming two originals and the required comparisons.',
        '承認済みの手順に、2種類の原本と必須の照合項目が明記された業務で利用できます。')));
      relabel();
    } catch (error) {
      if (stamp === epoch) message(error.message,true);
    } finally {
      if (stamp === epoch) {pending = false; render();}
    }
  }

  async function show(caseId, revision, head) {
    if (pending) return;
    const stamp = ++epoch;
    pending = true;
    message('');
    render();
    try {
      const result = await api(resultPath(caseId,revision),null,'GET');
      if (stamp !== epoch) return;
      selected = result;
      if (head) {
        latest = result;
        form.reset();
        operation = null;
        element('name').value = result.title;
        if (!element('person').readOnly) element('person').value = result.reviewer_name;
      }
      relabel();
    } catch (error) {
      if (stamp === epoch) message(error.message,true);
    } finally {
      if (stamp === epoch) {pending = false;render();}
    }
  }

  form.addEventListener('change', () => { if (!pending) { operation = null; relabel(); } });
  form.addEventListener('submit',async event => {
    event.preventDefault();
    if (pending || !plan || (!left.files.length && !right.files.length && (!latest || !stale(latest)))) {
      if (!pending && plan) message(ja('Choose an original to check.','照合に使う原本を選んでください。'),true);
      return;
    }
    const stamp = ++epoch;
    const data = new FormData();
    data.set('plan_id',plan.id);
    data.set('revision',String(latest?.revision || 0));
    if (latest) data.set('case_id',latest.case_id);
    data.set('title',element('name').value.trim());
    data.set('reviewer_name',element('person').value.trim());
    if (left.files[0]) data.set('left',left.files[0]);
    if (right.files[0]) data.set('right',right.files[0]);
    operation ||= crypto.randomUUID();
    pending = true;
    form.inert = true;
    render();
    message(ja('Checking the original documents…','原本を照合しています。'));
    try {
      const saved = await api(url(),data,'POST',operation);
      if (stamp !== epoch) return;
      latest = selected = saved;
      operation = null;
      left.value = right.value = '';
      const index = cases.findIndex(row => row.case_id === saved.case_id);
      if (index >= 0) cases[index] = saved;
      else {
        cases.unshift(saved);
        if (next !== null) next++;
      }
      message(caption(saved));
      relabel();
    } catch (error) {
      if (stamp === epoch) {
        if (error.details?.code === 'CASE_KEY_MISMATCH' || error.details?.code === 'CASE_IDENTITY_MISMATCH') {
          operation = null;
          message(ja('These originals refer to another case. The saved case is unchanged. Use “Start another case” to register it separately.',
            '登録済みの案件番号と異なるため、原本を差し替えませんでした。別の案件は「次の案件を登録」から登録してください。'), true);
        } else message(error.message,true);
      }
    } finally {
      if (stamp === epoch) {pending = false;form.inert=false;render();}
    }
  });
  element('new').onclick = () => {
    if (pending) return;
    selected = latest = operation = null;
    const person = element('person').value;
    form.reset();
    element('person').value = person;
    message('');
    relabel();
    element('name').focus();
  };
  element('list').onclick = event => {
    const button = event.target.closest('[data-original-case]');
    if (button) show(button.dataset.originalCase,number(Number(button.dataset.revision)),true);
  };
  element('result').onclick = event => {
    const button = event.target.closest('[data-original-revision]');
    if (button && selected) show(selected.case_id,number(Number(button.dataset.originalRevision)),false);
  };
  element('more').onclick = () => {if (next !== null) open(next);};
  let shownDay = japanDay();
  const refreshDay = () => {
    if (pending || panel?.hidden || shownDay === japanDay()) return;
    shownDay = japanDay();
    if (selected?.validity_day || cases.some(r => r.validity_day)) {
      operation = null;
      message('');
      relabel();
    }
  };
  window.addEventListener('focus', refreshDay);
  window.setInterval(refreshDay, 60000);
  return {open,sync,relabel};
})();
