"""Check the published SE100 surface against a fresh throwaway repository."""
import argparse, base64, hashlib, io, json, os, re, subprocess, sys, tempfile, zipfile
from pathlib import Path
from uuid import uuid4
from pypdf import PdfReader
from device_acceptance import ENDPOINT, EXPECTED, PEOPLE, PAGE, require

def sha(b):
    return hashlib.sha256(b).hexdigest()

BAD = re.compile('架空|fictional|fictitious|発表での呼称|担当者担当者',re.I)
def copy_ok(data,label):
    text = data if isinstance(data,str) else json.dumps(data,ensure_ascii=False)
    require(not BAD.search(text),'Unexpected copy: '+label)
def pdf(raw,where):
    doc=PdfReader(io.BytesIO(raw))
    text=''.join(x.extract_text() for x in doc.pages)
    require(len(text.strip())>20,where)
    copy_ok(text+str(doc.metadata),where)
    return re.sub(r'\s','',text)

def check(target,d):
    web=target/'app/web'
    files=target/'app/fixtures/demo_materials'
    data=d/'store'
    os.environ.update(HOME=str(d), JT_DATA=str(data), JT_MODE='LOCAL_OV',JT_STORE='local',JT_BUCKET='',JT_CODE_HASH=(target/'CODE_HASH').read_text().strip())
    subprocess.run([sys.executable,'-B',target/'app/storage/workspace_guard.py','init','--data',data],check=True)
    sys.path.insert(0,str(target/'app'))
    from main import app
    from domestic_expense import materials
    from reason_comparison import practice_display
    from comparison_questions import public_comparison
    require(materials()[3]=='4486582fb5e69cad3dab13bb9a4c8861db0cc4105e70ccaf630374b6cf4519e5','Changed scenario identity')
    for name in ('masters','expense'): copy_ok(practice_display(name),name)
    client=app.test_client()
    def get(url):
        r=client.get(url)
        require(r.status_code==200, url+' HTTP '+str(r.status_code))
        return r.data
    def obj(url):
        return json.loads(get(url))
    csrf=obj('/api/v1/session')['csrf']
    def post(url,**values):
        r=client.post(ENDPOINT+url,json=values,headers={'X-CSRF-Token':csrf,'Idempotency-Key':uuid4().hex})
        require(r.status_code==200,url+' HTTP '+str(r.status_code))
        return r.get_json()
    for file in [*(target/'app/templates').rglob('*.html'),*(web.rglob('*'))]:
        if file.suffix in ('.js','.html','.json','.txt','.css') and file.is_file():
            copy_ok(file.read_text(),file.name)
    overview=get(PAGE).decode()
    require(overview.count('経費精算の可否は、引き続き上長が判断します。')==1 and '本人の立替金額が分かりますか？' in overview,'Domestic copy')
    for p in ('demo','experience','review'):
        r=client.get('/assets/'+p+'/index.html?lang=en')
        require(r.status_code in (301,302) and r.location==PAGE+'?lang=en','Legacy link '+p)
    kit=json.loads((files/'kits.json').read_text())
    require('1円未満は切り捨てます。' in (files/'kits.json').read_text(),'Rounding text')
    help_data=json.loads((target/'app/fixtures/help_se100.json').read_text())
    menu=json.loads((target/'app/help_content.json').read_text())
    for lang,names in [('ja',list(PEOPLE.values())),('en',['Terumi In','Noboru Rei','Ai Ei','Eiji Shinku'])]:
        page=get('/?lang='+lang).decode()
        require(all('<span lang="'+lang+'">'+n+'</span>' in page for n in names) and all(x not in page for x in ('Google Cloud','Gemini','id="expense-comparison"','/assets/demo/evidence.js')),'Local home '+lang)
        require('id="se100-materials-jump"' in page and 'id="wb-materials"' in page,'Jump to materials')
        copy_ok(page,lang)
        for entry in ['',*menu[lang]['topics'],'questions','starter-kits',*('starter-kits/'+k for k in [*menu[lang]['kits'],*kit])]:
            copy_ok(get('/help/'+entry+'?lang='+lang).decode(),lang+entry)
        sources=set()
        for key in [q['id'] for q in help_data['questions']]:
            entry=obj('/api/v1/help/answer?id='+key+'&lang='+lang)['matches'][0]
            copy_ok(entry,key)
            sources.update(v['read_url'] for v in entry['sources'])
        opts=obj('/api/v1/help/scenarios?lang='+lang)['families'][0]['fields'][0]['options']
        require([o['label'] for o in opts]==names,lang+' help names')
        for n in range(1,13):
            scenario=obj('/api/v1/help/scenarios?lang='+lang+'&id=EXP-%03d'%n)
            copy_ok(scenario,str(n))
            sources.update(v['read_url'] for v in scenario['sources'])
        for link in sources:
            require(link.startswith('/help/sources/'),'Source outside help')
            copy_ok(get(link).decode(),link)
        for key,entry in kit.items():
            with zipfile.ZipFile(io.BytesIO(get('/help/starter-kits/'+key+'/download?lang='+lang))) as z:
                for v in entry['documents'].values():
                    require(z.read(v['filename'])==(files/v['asset']).read_bytes(),v['asset'])
        cards=public_comparison(app.extensions['jt'].repo,lang,on_device=True)[0]
        require(len(cards)==4,'Receipt cards')
        cited=0
        for card in cards:
            for src in card['sources']:
                if src['role']=='case_document':
                    require(sha(get(src['href'].split('#')[0]))==src['version_hash'],'Receipt reference mismatch')
                    cited+=1
        require(cited==4,'Missing receipts')
    pinned={'contract.pdf': 'd2a8794a4676d9543646440b17e7cec5f5442e91e8695095fe4f934d53eedca1', 'hotel_receipt.pdf': '4e400ae864d13c8710c798eeb4f8742d3754e9f771fbdec105d040ebcf1088da', 'november_invoice.pdf': '6abb1d436a0fb0ad4e3cf4bc1f6fcf04cd03df8d1708aafcd7b27ed39d0127a4', 'travel_procedure.pdf': 'c79133b2c86a62c0477340dc581132adedb0c54a3323f8795b7f3d281103739e'}
    for name,expected in pinned.items():
        raw=(files/name).read_bytes()
        require(sha(raw)==expected,name+' changed')
        extracted=pdf(raw,name)
        if name=='hotel_receipt.pdf':
            require('SoldTo' not in extracted and '宛名麗登様' in extracted and '¥0' not in extracted
                    and all(t in extracted for t in ['宿泊料金18,400円','宿泊税200円','18,600','2026年11月27日','TOMOHOTEL大阪']),
                    'Receipt payment, date and addressee')
            require('別の宿泊分' in kit['hotel-pdf']['ja']['intro'] and 'separate' in kit['hotel-pdf']['en']['intro'],
                    'Stay must be distinguished from JP-002')
        if name=='november_invoice.pdf':
            require(extracted.count('振込先')==1, 'Transfer heading')
    pdf(get('/assets/demo/jp-travel-stage-guide.pdf'),'stage guide')
    receipts={p.name:p.read_bytes() for p in (web/'samples/receipts').glob('*.pdf')}
    require(len(receipts)==7,'PDF count')
    for name,raw in receipts.items(): pdf(raw,name)
    sample=obj('/assets/samples/expense_files.json')
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(sample['base64']))) as z:
        for name in z.namelist():
            if name.endswith('.pdf'): require(z.read(name)==receipts[Path(name).name],name)
            elif name.endswith(('.txt','.json','.csv')): copy_ok(z.read(name).decode(),name)
    draft=obj(ENDPOINT)
    require({c['id']:c['name'] for c in draft['cases']}==PEOPLE,'Demo applicant list')
    after=post('/approve',revision=draft['revision'],confirmed=True)
    for key,actions in EXPECTED.items():
        require(tuple(after[k][key]['action_id'] for k in ('before','after'))==actions,key)
    require(obj(ENDPOINT)['after']==after['after'],'Approval history')
    probe=post('/evaluate',case_id='JP-002',claim_yen=18601,revision=after['revision'])
    require(probe['after']['action_id']=='return_for_correction','Changed amount')
    extra=post('/statement',case_id='JP-003',revision=after['revision'])
    require(extra['after']['action_id']=='ready_for_approval','Additional evidence')
    with zipfile.ZipFile(io.BytesIO(get(PAGE+'/materials.zip'))) as z:
        require(len(z.namelist())==19,'Demo export')
        for item in z.namelist():
            if item.endswith('.txt'):copy_ok(z.read(item).decode(),item)
    print('SE100_JT_PRESENTATION=PASS (JA/EN, sources, 12 PDFs, download archives and four decisions)',flush=True)

if __name__=='__main__':
    opts=argparse.ArgumentParser()
    opts.add_argument('--application',required=True,type=Path)
    args=opts.parse_args()
    with tempfile.TemporaryDirectory(prefix='jt54-display-') as tmp:
        check(args.application.resolve(),Path(tmp))
