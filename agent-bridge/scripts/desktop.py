"""向已启动的桌面宿主提交请求，受理后不回退到其他线路。"""
import json
import os
import shutil
import sqlite3
from contextlib import closing
import subprocess
import threading
from pathlib import Path
import time
import uuid

import candidates

DSH = Path.home()/'.agent-bridge-desktop'/'dsh'
ZCODE = Path.home()/'.agent-bridge-desktop'/'zcode'
MODES = ('desktop','auto','background','manual')
SCHEMA = """
CREATE TABLE IF NOT EXISTS wake_modes(
 gid INTEGER,target TEXT,sender TEXT,mode TEXT NOT NULL,
 PRIMARY KEY(gid,target,sender));
"""


def heartbeat(folder):
    try:
        data=json.loads((folder/'host.json').read_bytes())
        if data['version']==1 and 0<=time.time()-data['time']/1000<7:
            return data
    except (OSError,ValueError,KeyError,TypeError):
        pass
    return {}


def available(client):
    return bool(heartbeat(DSH if client=='dsh' else ZCODE)) if client in ('dsh','zcode') else False


def exchange(folder, body, timeout):
    key=uuid.uuid4().hex
    req=folder/(key+'.req')
    reply=folder/(key+'.req.reply')
    tmp=folder/(key+'.tmp')
    body.update(id=key,until=int((time.time()+timeout)*1000))
    try:
        with tmp.open('x',encoding='utf8') as out:
            json.dump(body,out,ensure_ascii=False)
        tmp.replace(req)
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            if reply.exists():
                result=json.loads(reply.read_bytes())
                if body.get('sid') and result.get('status')=='accepted' and result.get('sid')!=body['sid']:
                    return {'status':'unknown'}
                return result
            time.sleep(.1)
        return {'status':'unknown'}
    finally:
        for f in (tmp,req,reply):
            f.unlink(missing_ok=True)


def dsh(r,text,timeout=30):
    if not available('dsh'):
        return {'status':'offline'}
    return exchange(DSH,dict(sid=r.get('sid'),cwd=str(Path(r['cwd']).resolve(strict=True)),text=text),timeout)


def zproject(index, cwd, request):
    # 只查本机已登记的主目录与会话元数据。扩展还会通过宿主 API 复核。
    with closing(sqlite3.connect(index.as_uri()+'?mode=ro',uri=True,timeout=2)) as db:
        roots=db.execute("""SELECT p.project_id,r.root_path FROM projects p JOIN project_roots r
            USING(project_id) WHERE p.host_id='local' AND p.deleted=0 AND r.is_primary=1""")
        ids=[pid for pid,root in roots if Path(root).resolve()==cwd]
        if len(ids)!=1:
            return dict(status='workspace')
        if request.get('sid'):
            row=db.execute("""SELECT workspace_path,provider,model,json_extract(meta_json,'$.thoughtLevel')
                FROM tasks WHERE project_id=? AND task_id=? AND host_id='local' AND deleted=0 AND archived=0""",
                (ids[0],request['sid'])).fetchone()
            if not row or Path(row[0]).resolve()!=cwd:
                return dict(status='session')
            if request.get('model'):
                model=request['model']
                provider=request['provider']
                if not (row[2]==provider+'/'+model or (row[1],row[2])==(provider,model)) or (
                        request.get('effort') and request['effort']!=row[3]):
                    return dict(status='model')
        return dict(projectId=ids[0])


def zcode(r, text=None, op='send'):
    host=heartbeat(ZCODE)
    if not host.get('id'):
        return {'status':'offline'}
    if op=='grant':
        return exchange(ZCODE,dict(host=host['id'],op='grant'),120)
    cwd=Path(r['cwd']).resolve(strict=True)
    try:
        info=zproject(candidates.zconfig().parent/'tasks-index.sqlite',cwd,r)
        if 'status' in info:
            return info
        catalog=candidates.catalog('zcode') if op=='models' or r.get('model') else []
    except (sqlite3.Error,ValueError,OSError,KeyError):
        return dict(status='unavailable',code='local-index')
    if r.get('model') and not any((m['provider'],m['model'])==(r['provider'],r['model']) and
            (not r.get('effort') or r['effort'] in m['levels']) for m in catalog):
        return dict(status='model')
    payload={k:r.get(k) for k in ('sid','provider','model','effort')}
    payload.update(info,host=host['id'],cwd=str(cwd),text=text,op=op)
    result=exchange(ZCODE,payload,30 if op=='send' else 10)
    if op=='models' and result.get('status')=='online':
        live={(m['provider'],m['model']) for m in result['models']}
        result['models']=[m for m in catalog if (m['provider'],m['model']) in live]
    return result


def codex(r, text=None):
    """仅连接已有的本地 App Server，不启动独立服务。"""
    exe=shutil.which('codex.exe' if os.name=='nt' else 'codex')
    if not exe:
        return {'status':'unavailable'}
    proc=subprocess.Popen([exe,'app-server','proxy'],stdin=-1,stdout=-1,stderr=-3,
                          creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    timer=threading.Timer(25,proc.kill)
    timer.start()
    sent=False
    seq=0

    def rpc(method,params,notify=False):
        nonlocal seq
        seq+=1
        data=dict(method=method,params=params)
        if not notify:
            data['id']=seq
        proc.stdin.write((json.dumps(data)+'\n').encode())
        proc.stdin.flush()
        if notify:
            return
        for raw in proc.stdout:
            event=json.loads(raw)
            if 'method' not in event and event.get('id')==seq:
                if 'error' in event:
                    raise ValueError('Codex 拒绝 '+method)
                return event['result']
        raise EOFError

    try:
        rpc('initialize',dict(clientInfo=dict(name='agent_bridge',version='2.1.0'),capabilities={}))
        rpc('initialized',{},True)
        if text is None:
            return {'status':'online'}
        sid=r.get('sid')
        if sid:
            thread=rpc('thread/read',dict(threadId=sid,includeTurns=False))['thread']
            if thread['id']!=sid or Path(thread['cwd']).resolve()!=Path(r['cwd']).resolve():
                return {'status':'workspace'}
            if thread.get('status',{}).get('type')=='active':
                return {'status':'busy'}
            thread=rpc('thread/resume',dict(threadId=sid))['thread']
            if thread['id']!=sid:
                return {'status':'session'}
        else:
            sid=rpc('thread/start',dict(cwd=r['cwd'],sandbox='read-only'))['thread']['id']
        params=dict(threadId=sid,input=[dict(type='text',text=text)])
        for k in ('model','effort'):
            if r.get(k):
                params[k]=r[k]
        sent=True
        turn=rpc('turn/start',params)['turn']
        return dict(status='accepted' if turn.get('id') else 'unknown',sid=sid)
    except (EOFError,BrokenPipeError):
        return {'status':'unknown' if sent else 'offline'}
    finally:
        timer.cancel()
        proc.kill()
        proc.wait()
        proc.stdin.close()
        proc.stdout.close()


def route(r, text):
    client=r['client']
    if client=='dsh':
        return dsh(r,text)
    if client=='zcode':
        return zcode(r,text)
    if client=='codex':
        return codex(r,text)
    raise ValueError('不支持的客户端')


def check(client,cwd):
    try:
        if client=='codex':
            return codex({})
        if client=='zcode':
            return zcode(dict(cwd=cwd),op='check')
        return dict(status='online' if available(client) else 'offline')
    except (OSError,ValueError,subprocess.TimeoutExpired):
        return dict(status='unavailable')
