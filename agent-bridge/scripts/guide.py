"""交互引导的本地后端。默认只读，不发消息、不启动模型。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid

import desktop
import install

SOURCE = Path(__file__).resolve().parents[1]
CLIENTS = ('codex', 'zcode', 'dsh', 'antigravity')
MCP = 'agent-bridge'


def roots():
    user = Path.home()
    return dict(codex=Path(os.getenv('CODEX_HOME') or user/'.codex'),
                zcode=user/'.zcode', dsh=user/'.dsh', antigravity=user/'.gemini/config')


def skill(client):
    return roots()[client]/'skills'/MCP


def read(path, default=None):
    return json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else default


def encode(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2)+'\n').encode()


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
    try:
        if path.exists():
            shutil.copymode(path, tmp)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def managed(target):
    files = read(target/install.MARKER, {}).get('files', {})
    for rel in files:
        p = target/rel
        if Path(rel).is_absolute() or '..' in Path(rel).parts or p.is_symlink() or target.resolve() not in p.resolve().parents:
            raise ValueError('清单路径异常')
    return files


def inspect(client):
    root = roots()[client]
    target = skill(client)
    hints = dict(codex=['config.toml','sessions'], zcode=['cli','v2'],
                 dsh=['profiles','sessions'], antigravity=['../antigravity','../antigravity-ide'])
    detected = bool(shutil.which(client) or any((root/x).exists() for x in hints[client]))
    info = dict(detected=detected, installed=False, mode=None, home=None,
                mcp='cli-only', desktop='待检查', issues=[])
    try:
        files = managed(target)
        if files:
            info['installed'] = True
            for rel, digest in files.items():
                p = target/rel
                if not p.is_file() or install.digest(p)!=digest:
                    info['issues'].append(rel)
            cfg = read(target/'local.json', {})
            info.update(home=cfg.get('home'), mode=cfg.get('mode'))
        elif target.exists() and any(p.is_file() and '__pycache__' not in p.parts for p in target.rglob('*')):
            info['issues'].append('非安装器管理的目录')
        if client=='dsh':
            host = root/'profiles/desktop/node_modules/dsh-agent-bridge-host/package.json'
            info['desktop'] = '在线' if desktop.available('dsh') else ('已安装，待启动' if host.is_file() else '需桌面插件')
        if client=='zcode':
            base = root/'cli/plugins'
            lib = Path(os.getenv('BRIDGE_SUIAN_ROOT') or base/'marketplaces/suian-zcode-plugins/suian-zcode-app-mcp')
            info['desktop'] = '待验证网关' if shutil.which('node') and (base/'installed_plugins.json').is_file() and all(
                (lib/(n+'.mjs')).is_file() for n in ['control','sessions','common-client']) else '需检查 Node 和 Suian'
        if client=='codex':
            info['desktop'] = '实验性，需实测'
        if client=='antigravity':
            info['desktop'] = '仅手动通信'
        if client in ('codex','zcode'):
            _, _, entry = config(client)
            info['mcp'] = 'existing' if entry is not None else 'optional'
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        info['issues'].append('本地清单或配置无法解析，请检查后重试')
    return info


def config(client):
    root = roots()[client]
    if client=='codex':
        path = root/'config.toml'
        if not path.exists():
            return path, {}, None
        if sys.version_info < (3,11):
            raise ValueError('已有 TOML，需 Python 3.11+ 检查')
        import tomllib
        doc = tomllib.loads(path.read_text(encoding='utf-8-sig'))
        return path, doc, doc.get('mcp_servers',{}).get(MCP)
    path = root/'cli/config.json'
    doc = read(path,{})
    return path, doc, doc.get('mcp',{}).get('servers',{}).get(MCP)


def mcp_change(client, home, remove=False):
    path, doc, current = config(client)
    if path.is_symlink():
        raise ValueError('宿主配置为符号链接，保留原文件')
    args = [str(skill(client)/'scripts/bridge.py'), '--home', str(home), 'serve']
    entry = dict(command=sys.executable,args=args)
    if client=='zcode':
        entry.update(type='stdio', enabled=True, timeoutMs=60000)
    owner = Path.home()/'.agent-bridge-setup'/(client+'.json')
    if remove:
        if not owner.exists():
            return {}, '保留已有配置'
        if current is None:
            return {owner:None}, '已移除'
        if current != read(owner)['entry']:
            raise ValueError('MCP 配置已变化，保留原配置，请先核对')
    elif current is not None:
        return {}, '保留已有配置，请核对共享目录和命令'
    if client=='codex':
        if sys.version_info < (3,11):
            raise ValueError('安全合并 TOML 需要 Python 3.11+')
        import tomllib
        payload = path.read_bytes() if path.exists() else b''
        if remove:
            block = read(owner)['block'].encode()
            if payload.count(block)!=1:
                raise ValueError('Codex 配置块已编辑，停止卸载')
            payload = payload.replace(block,b'',1)
        else:
            block = '\n[mcp_servers.agent-bridge]\n'+''.join(
                f'{key} = {json.dumps(value,ensure_ascii=False)}\n' for key,value in entry.items())
            payload += block.encode()
        tomllib.loads(payload.decode('utf-8-sig'))
    else:
        block = ''
        servers = doc.setdefault('mcp',{}).setdefault('servers',{})
        if remove:
            del servers[MCP]
        else:
            servers[MCP] = entry
        payload = encode(doc)
    return {path:payload, owner:None if remove else encode(dict(entry=entry,block=block))}, '移除' if remove else '注册'


def survey():
    clients = {c:inspect(c) for c in CLIENTS}
    choices = [c for c,v in clients.items() if v['detected'] or v['installed']]
    homes = sorted({v['home'] for v in clients.values() if v['home']})
    return dict(clients=clients, choices=choices, homes=homes,
                questions=[dict(title='你希望哪些 AI 加入协作？',multi=True,options=choices),
                           dict(title='希望它们如何工作？',multi=False,options=list(desktop.MODES))])


def apply(action, selected, mode=None, home=None, mcp=(), preview=False):
    selected = list(dict.fromkeys(selected))
    if not selected or not set(mcp)<=set(selected) or not set(mcp)<={'codex','zcode'}:
        raise ValueError('请明确选择客户端，MCP 仅支持所选 Codex 和 ZCode')
    report = survey()
    if not home and len(report['homes'])>1:
        raise ValueError('发现多个数据目录，请明确指定 --home')
    home = Path(home or next(iter(report['homes']), Path.home()/'.agent-bridge')).expanduser().resolve()
    changes, summary, guards = {}, {}, {}
    for client in selected:
        info = report['clients'][client]
        target = skill(client)
        if target.is_symlink() or target.resolve()!=roots()[client].resolve()/'skills'/MCP:
            raise ValueError('目标技能目录已重定向，请检查路径')
        if action=='install' and not info['detected'] and not info['installed']:
            raise ValueError(f'{client} 未检测到，请核对宿主位置')
        if action!='install' and not info['installed']:
            raise ValueError(f'{client} 尚未安装')
        if info['home'] and Path(info['home']).resolve()!=home:
            raise ValueError('已有数据目录不同，停止以保护历史')
        if action=='install' and not mode:
            raise ValueError('请先选择模式')
        chosen = 'manual' if client=='antigravity' else mode or info['mode'] or 'desktop'
        if chosen not in desktop.MODES:
            raise ValueError('模式无效')
        files = managed(target)
        if not files and info['issues']:
            raise ValueError('无法接管已有目录')
        if SOURCE==target.resolve() or SOURCE in target.resolve().parents or target.resolve() in SOURCE.parents:
            raise ValueError('请从独立仓库运行安装和维护')
        if home==target.resolve() or target.resolve() in home.parents:
            raise ValueError('共享数据须保存在技能目录以外')
        for rel, digest in files.items():
            p = target/rel
            if p.exists() and install.digest(p)!=digest:
                raise ValueError(f'保留本地修改，停止操作 {p}')
        summary[client] = dict(mode=chosen, mcp='未改动', desktop=info['desktop'])
        if client in mcp or (action=='uninstall' and client in ('codex','zcode')):
            path = roots()[client]/('config.toml' if client=='codex' else 'cli/config.json')
            guards[path] = path.read_bytes() if path.exists() else None
            delta, status = mcp_change(client, home, action=='uninstall')
            changes.update(delta)
            summary[client]['mcp'] = status
        if action=='uninstall':
            changes.update({target/rel:None for rel in [*files,install.MARKER]})
        else:
            payload = install.payload(SOURCE)
            cfg = dict(home=str(home),python=sys.executable,mode=chosen)
            for rel in [*payload,'local.json']:
                p = target/rel
                if p.is_symlink() or target.resolve() not in p.resolve().parents or (p.exists() and rel not in files):
                    raise ValueError(f'保留非托管文件 {p}')
            changes.update({target/rel:src.read_bytes() for rel,src in payload.items()})
            changes[target/'local.json'] = encode(cfg)
            changes[target/install.MARKER] = encode(dict(version=1,files={
                rel:hashlib.sha256(changes[target/rel]).hexdigest() for rel in [*payload,'local.json']}))
            changes.update({target/rel:None for rel in files.keys()-payload.keys()-{'local.json'}})
    previous = {p:p.read_bytes() if p.exists() else None for p in changes}
    if any(previous[p]!=old for p,old in guards.items() if p in previous):
        raise ValueError('配置发生变化，请重新检查')
    changes = {p:v for p,v in changes.items() if v!=previous[p]}
    result = dict(action=action,home=str(home),clients=summary,preview=preview,changes=len(changes))
    if preview or not changes:
        return result
    backup = Path.home()/'.agent-bridge-setup/backups'/uuid.uuid4().hex
    backup.mkdir(parents=True,mode=0o700)
    result['backup'] = str(backup)
    done = []
    try:
        for i,(p,data) in enumerate(changes.items()):
            old = previous[p]
            if old is not None:
                atomic(backup/str(i),old)
            if (p.read_bytes() if p.exists() else None)!=old:
                raise ValueError('文件发生变化，操作已取消')
            if data is None:
                p.unlink()
            else:
                atomic(p,data)
            done.append(p)
        atomic(backup/'paths.json',encode([str(p) for p in done]))
    except Exception:
        for p in reversed(done):
            if previous[p] is None:
                p.unlink(missing_ok=True)
            else:
                atomic(p,previous[p])
        raise
    if action=='uninstall':
        for p in sorted({d for f in done for d in f.parents if d in [skill(c) for c in selected] or any(
                skill(c) in d.parents for c in selected)},key=lambda d:-len(d.parts)):
            try:
                p.rmdir()
            except OSError:
                pass
    return result


def loopback(client):
    # 仅运行通过清单检查的本地副本，绝不执行用户配置中的任意 command。
    path = skill(client)/'scripts/bridge.py'
    with tempfile.TemporaryDirectory() as tmp:
        messages = [
            dict(id=1,method='initialize',params=dict(protocolVersion='2025-06-18',
                capabilities={},clientInfo=dict(name='guide',version='1'))),
            dict(method='notifications/initialized'),
            dict(id=2,method='tools/list',params={})]
        wire = ''.join(json.dumps(dict(jsonrpc='2.0',**m))+'\n' for m in messages)
        try:
            proc = subprocess.run([sys.executable,str(path),'--home',tmp,'serve'],
                input=wire.encode(),capture_output=True,timeout=15)
            replies = {r.get('id'):r for r in map(json.loads,proc.stdout.splitlines())}
            return bool(not proc.returncode and replies[1]['result'] and replies[2]['result']['tools'])
        except (OSError,ValueError,KeyError,subprocess.TimeoutExpired):
            return False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='action',required=True)
    subs.add_parser('discover')
    for action in ('doctor','install','repair','upgrade','uninstall'):
        cmd = subs.add_parser(action)
        cmd.add_argument('--target',choices=CLIENTS,nargs='+',required=True)
        if action=='doctor':
            cmd.add_argument('--cwd')
            cmd.add_argument('--loopback',action='store_true')
        else:
            cmd.add_argument('--home')
            cmd.add_argument('--preview',action='store_true')
            if action!='uninstall':
                cmd.add_argument('--mcp',choices=['codex','zcode'],nargs='+',default=[])
                cmd.add_argument('--mode',choices=desktop.MODES,required=action=='install')
    cmd = subs.add_parser('intro')
    cmd.add_argument('--home')
    cmd.add_argument('--set',choices=['done','skip','reset'])
    a = parser.parse_args()
    if a.action=='discover':
        return survey()
    if a.action=='doctor':
        result = {c:inspect(c) for c in a.target}
        for c,v in result.items():
            if a.loopback:
                v['loopback'] = bool(v['installed'] and not v['issues'] and loopback(c))
            if a.cwd and c!='antigravity':
                if c=='zcode' and v['home']:
                    cfg = Path(v['home'])/'zcode-provider-path.txt'
                    if cfg.is_file():
                        os.environ['ZCODE_PERSONAL_PROVIDER_CONFIG_FILE'] = cfg.read_text(encoding='utf8')
                v['connection'] = desktop.check(c,str(Path(a.cwd).resolve(strict=True))).get('status')
        return result
    if a.action=='intro':
        from bridge import data_home
        path = data_home(a.home)/'onboarding.json'
        if a.set:
            atomic(path,encode(dict(state=a.set)))
        return dict(state=read(path,{}).get('state','pending'),mode=read(SOURCE/'local.json',{}).get('mode'))
    return apply(a.action,a.target,getattr(a,'mode',None),a.home,getattr(a,'mcp',()),a.preview)


if __name__=='__main__':
    sys.stdout.reconfigure(encoding='utf8')
    try:
        print(json.dumps(main(),ensure_ascii=False))
    except (OSError,ValueError,KeyError,TypeError,AttributeError) as exc:
        print(json.dumps(dict(error=str(exc)),ensure_ascii=False))
        sys.exit(2)
