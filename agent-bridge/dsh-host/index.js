import fs from 'node:fs/promises'
import path from 'node:path'
import os from 'node:os'

export const inject = ['sessionController','workspaceRegistry']
export async function submit(ctx, req) {
  const reg = ctx.workspaceRegistry
  const api = ctx.sessionController
  if (!path.isAbsolute(req.cwd) || !req.text?.trim() || req.text.length > 100000)
    throw Error('invalid')
  let sid = req.sid
  if (sid) {
    if (!/^session-[0-9a-f-]{36}$/i.test(sid) || reg.archivedSessionIds?.includes(sid))
      throw Error('session')
    const registered = reg.list().find(w => w.sessionIds.includes(sid))
    // 旧 headless 会话可能仍在“未分组”，只接受宿主确认的原工作目录。
    const cwd = registered?.path ?? (await api.list({},AbortSignal.timeout(5000)))
      .items.find(item => item.sessionId === sid)?.cwd
    if (!cwd || path.relative(cwd,req.cwd)) throw Error('workspace')
  } else {
    const ws = await reg.resolveByPath(req.cwd) ?? await reg.create(req.cwd,path.basename(req.cwd))
    if (!ws || path.relative(ws.path,req.cwd)) throw Error('workspace')
    sid = (await api.create({workspaceId:ws.id})).sessionId
  }
  if (!sid || Date.now()>req.until) throw Error('expired')
  await api.prompt({sessionId:sid, requestId:req.id, mode:'followup',
    content:[{type:'text',text:req.text}]},AbortSignal.timeout(20000))
  return {sid,status:'accepted'}
}

export function apply(ctx) {
  const dir = path.join(os.homedir(),'.agent-bridge-desktop','dsh')
  let busy=false, closed=false, last=0
  async function write(file, data) {
    await fs.writeFile(file+'.'+process.pid,JSON.stringify(data),{mode:0o600})
    await fs.rename(file+'.'+process.pid,file)
  }
  async function check() {
    if (busy || closed) return
    busy=true
    try {
      if (Date.now()-last>2000) {
        await fs.mkdir(dir,{recursive:true,mode:0o700})
        await write(path.join(dir,'host.json'),{version:1,pid:process.pid,time:Date.now()})
        last=Date.now()
      }
      for(const name of await fs.readdir(dir)) {
        if(closed || !/^[a-f0-9]{32}\.req$/.test(name)) continue
        const file=path.join(dir,name), lock=file+'.claimed'
        try {await fs.rename(file,lock)} catch {continue}
        let reply={status:'unknown'}
        try {
          const req=JSON.parse(await fs.readFile(lock,'utf8'))
          if(req.id+'.req'!==name || !Number.isSafeInteger(req.until) || Date.now()>req.until) continue
          reply=await submit(ctx,req)
        } catch(e) {
          if(['workspace','session','invalid','expired'].includes(e.message)) reply.status=e.message
        } finally {await fs.unlink(lock).catch(()=>{})}
        await write(file+'.reply',reply)
      }
    } finally {busy=false}
  }
  const timer=setInterval(()=>check().catch(()=>{}),500)
  ctx.on('dispose',()=>{closed=true;clearInterval(timer)})
}
