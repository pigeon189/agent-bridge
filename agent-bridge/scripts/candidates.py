"""本机模型目录、候选选择与 ZCode stdio 会话。"""
import json
import os
from pathlib import Path
import subprocess
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS candidates(
 name TEXT PRIMARY KEY, client TEXT, provider TEXT, model TEXT, effort TEXT);
CREATE TABLE IF NOT EXISTS wake_choice(
 gid INTEGER,target TEXT,sender TEXT,provider TEXT,model TEXT,effort TEXT,
 PRIMARY KEY(gid,target,sender));
"""


def zconfig():
    paths = [Path(os.environ['ZCODE_PERSONAL_PROVIDER_CONFIG_FILE'])] if os.getenv(
        'ZCODE_PERSONAL_PROVIDER_CONFIG_FILE') else [
        Path.home()/'.zcode/v2/provider_config.json',Path('E:/ZCodeData/.zcode/v2/provider_config.json')]
    for path in paths:
        if path.is_file():
            return path.resolve()
    raise ValueError('请指定 ZCODE_PERSONAL_PROVIDER_CONFIG_FILE')


def zcatalog(cfg):
    rules = cfg['modelConfigRules']
    specs = {}
    for key in ('providerModelRules','manualProviderModelRules'):
        for row in rules.get(key,[]):
            rule = specs.setdefault((row['providerId'],row['modelId']),{})
            rule.update(row['config'])
    result = []
    for p in cfg['providerConfigRules']['providerRules']:
        pid = p['providerId']
        for mid in dict.fromkeys(p['config'].get('modelOrder',[])):
            config = specs.get((pid,mid),{})
            if config.get('enabled') is False:
                continue
            levels = (config.get('optionSpecs') or {}).get('reasoningLevel',{}).get('values',[])
            result.append(dict(provider=pid,label=p.get('providerName',pid),model=mid,levels=levels))
    return result


def catalog(client):
    if client=='zcode':
        return zcatalog(json.loads(zconfig().read_text(encoding='utf-8-sig'))['config'])
    if client=='dsh':
        return [dict(provider='managed',label='使用 dsh 已保存的凭据',model='default',levels=[]),
                dict(provider='headless',label='沿用 headless 原配置',model='default',levels=[])]
    root = Path(os.environ.get('CODEX_HOME',Path.home()/'.codex'))
    models = json.loads((root/'models_cache.json').read_text(encoding='utf8'))['models']
    return [dict(provider='default',label='Codex 当前供应商',model=m['slug'],
                 levels=[x['effort'] for x in m['supported_reasoning_levels']])
            for m in models if m.get('visibility')!='hide']


def validate(client, choice, items=None):
    for m in (catalog(client) if items is None else items):
        if (m['provider'],m['model'])==(choice['provider'],choice['model']):
            if choice['effort'] in (m['levels'] or ['']):
                return
    raise ValueError('当前目录没有这个供应商、模型或思考强度，已停止，未使用默认模型')


def pick(rows, label):
    if not rows:
        raise ValueError('没有可选项')
    for i,(_,text) in enumerate(rows,1):
        print(i,text)
    n = int(input('选择'+label+'编号：'))
    if not 1<=n<=len(rows):
        raise ValueError('编号超出范围')
    return rows[n-1][0]


def select(db,a,items=None):
    if items is None:
        items = catalog(a.client)
    if not a.provider and not a.model and not a.effort:
        a.provider = pick(list(dict((m['provider'],m['label']) for m in items).items()),'供应商')
        item = pick([(m,m['model']) for m in items if m['provider']==a.provider],'模型')
        a.model = item['model']
        if item['levels']:
            a.effort = pick([(x,x) for x in item['levels']],'思考强度')
    validate(a.client,vars(a),items)
    db.execute('INSERT OR REPLACE INTO candidates VALUES(?,?,?,?,?)',
               (a.name,a.client,a.provider,a.model,a.effort))


def selection(choice):
    model = dict(providerId=choice['provider'],modelId=choice['model'])
    if choice['effort']:
        model['options'] = dict(reasoningLevel=choice['effort'])
    return model


def verify(snapshot,choice):
    actual = snapshot['session']['model']
    level = snapshot['settings']['thoughtLevel'].get('current')
    if (actual['providerId'],actual['modelId'])!=(choice['provider'],choice['model']) or (
            choice['effort'] and level!=choice['effort']):
        raise ValueError('ZCode 回报的模型或思考强度不符，停止提交')


def zrun(cmd,env,cwd,choice,sid=None,prompt=None,probe=False):
    env = env.copy()
    env['ZCODE_PERSONAL_PROVIDER_CONFIG_FILE'] = str(zconfig())
    proc = subprocess.Popen(cmd[:2]+['app-server'],cwd=cwd,env=env,stdin=-1,stdout=-1,
        stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    timer = threading.Timer(180,proc.kill)
    timer.start()
    seq = 0

    def write(obj):
        proc.stdin.write((json.dumps(obj)+'\n').encode())
        proc.stdin.flush()

    def rpc(method,**fields):
        nonlocal seq
        seq += 1
        write(dict(id=seq,method=method,params=fields))
        for line in proc.stdout:
            msg = json.loads(line)
            if 'id' not in msg:
                continue
            if 'method' in msg:
                write(dict(id=msg['id'],error=dict(code=-32601,message='unsupported')))
            elif msg['id']==seq:
                if 'error' in msg:
                    raise ValueError('ZCode 拒绝 '+method+'，错误码 '+str(msg['error'].get('code')))
                return msg['result']
        raise TimeoutError('未得到 ZCode 回执，请检查会话，勿重复付费提交')
    try:
        model = selection(choice)
        thought = dict(thoughtLevel=choice['effort']) if choice['effort'] else {}
        new_session = not sid
        if sid:
            snap = rpc('session/resume',sessionId=sid,**thought)
        else:
            snap = rpc('session/create',workspace=dict(workspacePath=cwd,workspaceKey=cwd),
                       mode='guarded',model=model,titleGenerationEnabled=False,**thought)
        session = snap['session']
        if sid and session['sessionId']!=sid:
            raise ValueError('返回了其他会话')
        sid = session['sessionId']
        if Path(session['workspace']['workspacePath']).resolve()!=Path(cwd).resolve():
            raise ValueError('工作区不匹配')
        if session['status'] in ('running','waiting','paused'):
            raise ValueError('会话忙碌，暂不发送')
        verify(snap,choice)
        if prompt is None:
            return sid
        if new_session:
            print(json.dumps(dict(session=sid,model=choice['model'],effort=choice['effort'])),flush=True)
        rpc('session/send',sessionId=sid,modelSelection=model,content=prompt,
            expectedRevision=snap['runtime']['stateRevision'])
        while True:
            time.sleep(1)
            snap = rpc('session/read',sessionId=sid,messageLimit=1)
            verify(snap,choice)
            state = snap['session']['status']
            if state in ('completed','idle'):
                if probe and 'BRIDGE75' not in json.dumps(snap.get('messages',[])):
                    return 'unknown'
                return 'returned'
            if state in ('error','waiting','paused'):
                return 'unknown'
    finally:
        timer.cancel()
        proc.kill()
        proc.wait()
        proc.stdin.close()
        proc.stdout.close()
