"""Exercise compound requirements and original-case revisions through the SE100 UI's API."""
import argparse
from http.cookies import SimpleCookie
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import tempfile
from uuid import uuid4


VERSION = '1.0.98-se100.54'
POLICY = '入館申請書と本人確認票の申請番号が一致し、依頼部署も一致する場合に限り、入館証を交付する。'
WID_GOAL = '【品質確認】入館申請書と本人確認票の照合'


def require(value,message):
    if not value:
        raise RuntimeError(message)


def multipart(fields, documents):
    boundary = uuid4().hex
    raw = BytesIO()
    for name,value in fields.items():
        raw.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    for slot,(name,content,mime) in documents.items():
        raw.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{slot}"; filename="{name}"\r\n'
                  f'Content-Type: {mime}\r\n\r\n'.encode())
        raw.write(content + b'\r\n')
    raw.write(f'--{boundary}--\r\n'.encode())
    return raw.getvalue(), f'multipart/form-data; boundary={boundary}'


class Client:
    def __init__(self, transport, cookies=None):
        self.transport = transport
        self.cookies = cookies if cookies is not None else SimpleCookie()
        self.csrf = self.get('/session')['csrf']

    def request(self,path,data=None,content_type='application/json',key=None,status=200,raw=False):
        h = {'Cookie':'; '.join(f'{n}={v.value}' for n,v in self.cookies.items()),'X-JT-Language':'ja'}
        if data is not None:
            h.update({'X-CSRF-Token':self.csrf,'Idempotency-Key':key or uuid4().hex,'Content-Type':content_type})
        code, headers, payload = self.transport('GET' if data is None else 'POST','/api/v1'+path,h,data)
        for name,value in headers:
            if name.lower() == 'set-cookie':
                self.cookies.load(value)
        require(code == status, f'{path}: expected {status}, got {code}: {payload[:420]!r}')
        return payload if raw else json.loads(payload)

    def get(self,path,**kwargs):
        return self.request(path,**kwargs)

    def post(self,path,body,**kwargs):
        return self.request(path,json.dumps(body,ensure_ascii=False).encode(),**kwargs)

    def upload(self,path,fields,documents,**kwargs):
        return self.request(path,*multipart(fields,documents),**kwargs)


def approval(owner, signer, wid, policy=POLICY, source_id=None, version=-1):
    fields = {'workspace_id':wid}
    if source_id:
        fields['source_id']=source_id
    source = owner.upload('/sources',fields,{'file':('entry-procedure.txt',policy.encode(),'text/plain')})
    labels = {'request_number':'入館申請書の申請番号','proof_number':'本人確認票の申請番号',
              'request_team':'入館申請書の依頼部署','proof_team':'本人確認票の依頼部署'}
    domain = {'schema_version':'1.0','domain_id':'entry_records','version':version+1,'title':'入館申請確認','goal':WID_GOAL,
        'input_fields':[{'field_id':key,'type':'string','label':value,'description':value,'required':True}
                        for key,value in labels.items()],
        'state_fields':[{'field_id':'phase','label':'処理段階','type':'string','description':'現在の処理段階','required':False}],'default_action_id':'hold','source_hashes':{source['source_id']:source['version_hash']},
        'actions':[{'action_id':key,'label':title,'description':title,'terminal':True,'effects':[],'disposition':disp}
                   for key,title,disp in [('send','責任者の判断に回す','PROPOSE'),('hold','確認待ち','HOLD')]],
        'rules':[{'rule_id':'originals_match','priority':1,'statement':policy,'action_id':'send','approved_by':None,
                  'when':{'all':[{'field_id':field,'operator':'eq','rhs_field_id':rhs}
                                 for field,rhs in [('request_number','proof_number'),('request_team','proof_team')]],'any':[]},
                  'source_refs':[{'source_id':source['source_id'],'version_hash':source['version_hash'],
                                  'locator':'line:1','quote':policy}]}]}
    draft = owner.post('/domains/draft',{'workspace_id':wid,'domain':domain})
    link = owner.post(f'/workspaces/{wid}/approval-requests',{'kind':'workflow','target':draft['draft_id'],
                      'base_version':version,'reviewer_name':'確認担当','approver_name':'承認担当'})
    signer.post('/approval-requests/confirm',{'request_id':link['request_id'],'token':link['token'],
                'reviewer_name':'承認担当','confirmed':True})
    return source


def form(title,number,team):
    return (title+'.txt',(f'{title}\n申請番号: {number}\n依頼部署: {team}\n').encode(),'text/plain')


def text_pdf(title, lines):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    key = NameObject
    writer = PdfWriter()
    page = writer.add_blank_page(600,800)
    page[key('/Resources')] = DictionaryObject({key('/Font'):DictionaryObject({key('/F1'):DictionaryObject({
        key('/Type'):key('/Font'),key('/Subtype'):key('/Type1'),key('/BaseFont'):key('/Helvetica')})})})
    commands = 'BT /F1 14 Tf 45 750 Td 22 TL ' + ' T* '.join(f'({line}) Tj' for line in (title,*lines)) + ' ET'
    stream = DecodedStreamObject()
    stream.set_data(commands.encode('ascii'))
    page[key('/Contents')] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return (title+'.pdf',output.getvalue(),'application/pdf')


def check_pdfs(owner, signer):
    wid = owner.post('/workspaces',{'goal':'Check two original text PDFs','approval_process':'review_then_approve'})['workspace_id']
    policy = ('Required documents: Entry request and Identity form. '
              'The application number and requesting department on both documents must match.')
    approval(owner,signer,wid,policy=policy)
    root = f'/workspaces/{wid}/original-cases'
    plan = owner.get(root)['plan']
    require(plan and plan['fields']==['application number','requesting department'],plan)
    left = text_pdf('Entry request',['Application number: V-3030','Requesting department: Facilities'])
    right = text_pdf('Identity form',['Application number: V-3030','Requesting department: Facilities'])
    row = owner.upload(root,{'title':'PDF original pair','reviewer_name':'Test operator','revision':0,'plan_id':plan['id']},
                       {'left':left,'right':right})
    source_ids = {original['source_id'] for original in row['originals']}
    require(row['status']=='matched' and all(
        {ref['source_id'] for ref in item['source_refs'] if ref['locator']=='page:1'} == source_ids
        for item in row['checks']), 'A PDF field did not retain both original page references.')
    result = f"{root}/{row['case_id']}/{row['revision']}/originals"
    require(owner.get(f'{result}/0',raw=True)==left[1] and owner.get(f'{result}/1',raw=True)==right[1],
            'Downloading the documents changed the original PDFs.')
    print('PASS 2点のテキストPDFで番号・部署を照合し、それぞれの原本ページを記録。',flush=True)


def check_intake():
    from adapters.source_locations import SourceLocations
    from core.models import digest
    from request_language import clear_language, select_language
    from requirements_review import ASPECTS, verified_review

    raw = {'observations':[], 'questions':[], 'checks':[
        {'aspect':aspect, 'finding':'→', 'status':'not_provided', 'source_refs':[]} for aspect in ASPECTS]}

    def review(policy, request, proof):
        blobs = {'rule':policy.encode(), 'request':request, 'proof':proof}
        files = (('rule','手順書.txt'),('request','入館申請書.txt'),('proof','本人確認票.txt'))
        sources = [{'name':name, 'source_id':key, 'blob_id':key, 'version_hash':digest(blobs[key]),
                    'mime':'text/plain'} for key,name in files]
        language = select_language('ja')
        try:
            result, issues = verified_review(raw,SourceLocations(sources,blobs,layout_pdf=True))
        finally:
            clear_language(language)
        require(not issues,'Initial review did not retain valid original references.')
        questions = [q for q in result['questions'] if q.get('identifier_check')]
        confirmed = [entry['identifier_check'] for entry in result['confirmed_case_evidence']
                     if entry.get('identifier_check')]
        return questions, confirmed

    questions, confirmed = review(POLICY,form('入館申請書','V-1001','総務部')[1],
                                  form('本人確認票','V-1001','経理部')[1])
    require(len(questions)==1 and questions[0]['identifier_check']['field']=='依頼部署'
            and {ref['source_id'] for ref in questions[0]['source_refs']} == {'rule','request','proof'}
            and [(item['field'],item['status']) for item in confirmed] == [('申請番号','matched')],
            'Initial review lost a field or original reference in the compound requirement.')
    print('PASS 資料整理では番号の一致を記録し、部署の不一致だけを手順書と両原本の根拠付きで質問。',flush=True)

    policy = '入館申請書と本人確認票の申請日と申請額が一致した場合に限り、承認者に回す。'
    def original(title, day, amount):
        return f'{title}\n申請日: {day}\n申請額: {amount}\n'.encode()

    left = original('入館申請書','2024/2/29','18,600円')
    questions, confirmed = review(policy,left,original('本人確認票','2024年2月29日','JPY 18600'))
    require(not questions and [(item['field'],item['status']) for item in confirmed]
            == [('申請日','matched'),('申請額','matched')], 'Valid day and yen amount were not compared by value.')
    questions, confirmed = review(policy,left,original('本人確認票','2024-02-30','18600'))
    require(not confirmed and [(q['identifier_check']['field'],q['identifier_check']['status']) for q in questions]
            == [('申請日','unverified_key'),('申請額','unverified_key')], 'Invalid date or implicit currency was accepted.')
    questions, confirmed = review(policy,left,original('本人確認票','2024-02-29','USD 18600'))
    require(len(confirmed)==1 and len(questions)==1 and questions[0]['identifier_check']['status']=='mismatch',
            'Identical numbers in different currencies were treated as a match.')
    print('PASS 同じ暦日と同額の円表記を照合。存在しない日付、通貨不明、異なる通貨は保留。',flush=True)


def workflow(owner, signer):
    wid = owner.post('/workspaces',{'goal':WID_GOAL,'approval_process':'review_then_approve'})['workspace_id']
    source = approval(owner,signer,wid)
    prior_case = {'case_id':'practice-case','domain_id':'entry_records','split':'dev','stratum':'normal',
                  'raw_text':'試行用データ','initial_state':{},
                  'facts':{'request_number':'P-0','proof_number':'P-0','request_team':'試行部','proof_team':'試行部'}}
    owner.post('/cases/import',{'workspace_id':wid,'cases':[prior_case],'reviewer_name':'確認担当'})
    run = owner.post('/runs',{'workspace_id':wid,'arm':'C_JT_RULES','split':'dev','approved_version':0,
                             'case_ids':['practice-case'],'reviewer_name':'確認担当'})['run_id']
    baseline = owner.post(f'/runs/{run}/step',{})['receipt']
    require(baseline['action_id']=='send','Practice rule did not execute.')
    root = f'/workspaces/{wid}/original-cases'
    plan = owner.get(root)['plan']
    require(plan and plan['fields']==['申請番号','依頼部署'] and plan['titles']==['入館申請書','本人確認票'],plan)
    body = {'title':'案件A','reviewer_name':'確認担当','revision':0,'plan_id':plan['id']}
    first = form('入館申請書','V-2101','設備管理部')
    wrong = form('本人確認票','V-2101','総務部')
    proof = form('本人確認票','V-2101','設備管理部')
    receipt = uuid4().hex
    held = owner.upload(root,body,{'left':first,'right':wrong},key=receipt)
    require(held['status']=='hold' and {x['field']:x['status'] for x in held['checks']}==
            {'申請番号':'matched','依頼部署':'mismatch'},held['checks'])
    require(held==owner.upload(root,body,{'left':first,'right':wrong},key=receipt),'Duplicate accepted.')
    detail = f'{root}/{held["case_id"]}'
    corrected = owner.upload(root,{**body,'case_id':held['case_id'],'revision':1},{'right':proof})
    require(corrected['status']=='matched' and corrected['revision']==2 and
            corrected['previous_record_hash']==held['record_hash'],'The corrected original did not pass.')
    require(owner.get(detail+'/1')==held and owner.get(detail+'/1/originals/1',raw=True)==wrong[1] and
            owner.get(detail+'/2/originals/1',raw=True)==proof[1],'A recorded original was replaced in place.')
    require(owner.get(detail+'/1/procedure/0',raw=True)==POLICY.encode(),'The approved procedure could not be reopened.')
    require(owner.get(detail+'/2/originals/0',raw=True)==first[1],'Unchanged original not retained.')

    duplicate = owner.upload(root,{**body,'case_id':held['case_id'],'revision':1},{'right':wrong},status=409)
    require(duplicate['error']['code']=='VERSION_CONFLICT','A stale revision overwrote the saved result.')
    next_case = owner.upload(root,{**body,'title':'案件B'},
                            {'left':form('入館申請書','V-2102','総務部'),'right':form('本人確認票','V-2102','総務部')})
    require(next_case['case_id']!=held['case_id'] and next_case['status']=='matched','Failed to intake a second case.')
    missing = owner.upload(root,{**body,'title':'原本が1点の案件'},{'left':first})
    require(missing['status']=='hold' and all(r['records'][1]['document_status']=='missing_original' for r in missing['checks']),
            'A missing original did not hold.')
    same_original = ('duplicate.txt',('入館申請書\n本人確認票\n申請番号: V-2101\n依頼部署: 設備管理部\n').encode(),'text/plain')
    duplicate_document = owner.upload(root,{**body,'title':'合冊の重複'},{'left':same_original,'right':same_original})
    require(duplicate_document['status']=='hold' and all(
        x['records'][0]['document_status']=='same_original' for x in duplicate_document['checks']),'The same bytes counted as two originals.')
    require(owner.get(f'/runs/{run}')['tasks'][0]['receipt_ids']==[baseline['receipt_id']],'The existing evaluation changed.')
    # Replacing the approved procedure stales the new writes without losing the earlier decision or evidence.
    owner.upload('/sources',{'workspace_id':wid,'source_id':source['source_id']},
                 {'file':('entry-revised.txt',(POLICY+'\n改訂日: 2026-12-12。').encode(),'text/plain')})
    require(owner.get(root)['plan'] is None,'A stale approval still accepts originals.')
    denied = owner.upload(root,{**body,'title':'改訂中の案件'},{'left':first},status=409)
    require(denied['error']['code']=='STALE','A new original used superseded approval.')
    require(owner.get(detail+'/2/procedure/0',raw=True)==POLICY.encode(),'Revised procedure overwrote the historical version.')
    print('PASS 原本付き案件Aを部署不一致で止め、訂正前後の原本を保持し、同じ承認で案件Bを照合。試行と履歴の継続、再送・版ずれ・未提出も検証。',flush=True)
    return detail, held, corrected, wrong[1], proof[1]


def local(root):
    sys.path.insert(0,str(root/'app'))
    with tempfile.TemporaryDirectory(prefix='jt-original-cases-50-') as work:
        path = Path(work)
        os.environ.update(JT_MODE='LOCAL_OV',JT_DATA=str(path/'data'),JT_STORE='local',JT_BUCKET='')
        os.environ.pop('JT_SESSION_SECRET',None)
        from storage.workspace_guard import enroll
        enroll(path/'data','init')
        import config
        from main import create_app
        from storage import workspace_backup
        check_intake()

        def factory(app):
            def send(method,url,headers,data):
                with app.test_client(use_cookies=False) as client:
                    response = client.open(url,method=method,headers=headers,data=data)
                    return response.status_code,list(response.headers.items()),response.data
            return send

        send = factory(create_app(testing=True))
        owner = Client(send)
        signer = Client(send)
        detail, held, corrected, wrong, proof = workflow(owner,signer)
        check_pdfs(owner,signer)
        archive = path/'workspace.zip'
        version, count = workspace_backup.create(path/'data',archive,VERSION)
        require(version==VERSION and count>=7,'Backup omitted original files or procedure.')
        restored = path/'restored'
        require(workspace_backup.restore(archive,restored)==(version,count),'Restore count differs.')
        config.DATA=restored
        reopened = Client(factory(create_app(testing=True)),owner.cookies)
        require(reopened.get(detail+'/1')==held and reopened.get(detail+'/2')==corrected and
                reopened.get(detail+'/1/originals/1',raw=True)==wrong and
                reopened.get(detail+'/2/originals/1',raw=True)==proof and
                reopened.get(detail+'/2/procedure/0',raw=True)==POLICY.encode(),'Archive did not preserve the new path.')
        print('PASS 別の保存先に復元し、旧版の規程と案件Aの原本2版を照合。',flush=True)


def live(socket):
    from device_acceptance import LocalConnection
    def send(method,url,headers,data):
        connection = LocalConnection(socket,30)
        try:
            connection.request(method,url,data,headers)
            response=connection.getresponse()
            return response.status,response.getheaders(),response.read()
        finally:
            connection.close()
    owner = Client(send)
    require(owner.get('/health')['package_version']==VERSION,'Unexpected SE100 version.')
    signer=Client(send)
    workflow(owner,signer)
    check_pdfs(owner,signer)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--application',type=Path,required=True)
    parser.add_argument('--socket',type=Path)
    args=parser.parse_args()
    if args.socket:
        live(args.socket)
    else:
        local(args.application.resolve())
    print('SE100_JT_ORIGINAL_CASES=PASS',flush=True)
