"""向已启动的桌面宿主提交请求，受理后不回退到其他线路。"""
import json
import os
import shutil
import subprocess
import threading
from pathlib import Path
import time
import uuid

import candidates

DSH = Path.home()/'.agent-bridge-desktop'/'dsh'
MODES = ('desktop','auto','background','manual')
SCHEMA = """
CREATE TABLE IF NOT EXISTS wake_modes(
 gid INTEGER,target TEXT,sender TEXT,mode TEXT NOT NULL,
 PRIMARY KEY(gid,target,sender));
"""


def available(client):
    if client=='dsh':
        try:
            data=json.loads((DSH/'host.json').read_bytes())
            return data['version']==1 and 0<=time.time()-data['time']/1000<7
        except (OSError,ValueError,KeyError,TypeError):
            return False
    return False


def dsh(r,text,timeout=30):
    if not available('dsh'):
        return {'status':'offline'}
    key=uuid.uuid4().hex
    req=DSH/(key+'.req')
    reply=DSH/(key+'.req.reply')
    tmp=DSH/(key+'.tmp')
    body=dict(id=key,sid=r.get('sid'),cwd=str(Path(r['cwd']).resolve(strict=True)),
              text=text,until=int((time.time()+timeout)*1000))
    try:
        with tmp.open('x',encoding='utf8') as out:
            json.dump(body,out,ensure_ascii=False)
        tmp.replace(req)
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            if reply.exists():
                result=json.loads(reply.read_bytes())
                if r.get('sid') and result.get('status')=='accepted' and result.get('sid')!=r['sid']:
                    return {'status':'unknown'}
                return result
            time.sleep(.1)
        return {'status':'unknown'}
    finally:
        for f in (tmp,req,reply):
            f.unlink(missing_ok=True)




def zcode(r, text=None, op='send'):
    config = candidates.zconfig()
    node = shutil.which('node')
    if not node:
        return {'status':'unavailable'}
    payload = {k:r.get(k) for k in ('cwd','sid','provider','model','effort')}
    payload.update(data=str(config.parent.parent),text=text,op=op)
    result = subprocess.run([node,str(Path(__file__).with_name('zdesktop.mjs'))],
        input=json.dumps(payload).encode(),stdout=subprocess.PIPE,stderr=subprocess.PIPE,
        timeout=65,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    return json.loads(result.stdout)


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
