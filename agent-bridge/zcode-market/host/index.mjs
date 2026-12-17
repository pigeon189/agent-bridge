// 仅使用 ZCode 扩展 API 和 Node 内置模块。请求不包含任意方法名或可执行代码。
import * as fs from 'node:fs/promises'
import path from 'node:path'
import os from 'node:os'
import {randomUUID} from 'node:crypto'

const dir = path.join(os.homedir(), '.agent-bridge-desktop', 'zcode')
const sessionId = /^sess_[a-zA-Z0-9._-]+$/
let timer, active

export async function handle(ctx, r, live = () => true) {
  let submitted = false
  try {
    const valid = () => live() && Number.isFinite(r.until) && Date.now() < r.until
    if (!valid()) return {status:'expired'}
    if (r.op === 'grant') {
      const {granted} = await ctx.grants.request()
      return {status:['sessions.read','sessions.write'].every(g=>granted.includes(g))?'granted':'not-granted'}
    }
    if (r.op === 'models') {
      const models = await ctx.models.list()
      return {status:'online',models:models.map(m=>({provider:m.providerId,label:m.providerName,model:m.modelId}))}
    }
    const {projects} = await ctx.sessions.listProjects({})
    const available = projects.filter(({project:p})=>p.kind==='app' && p.projectId===r.projectId && !p.sourceServerId)
    if (available.length !== 1) return {status:'workspace'}
    const project = available[0].project
    if (r.op==='check') return {status:'online'}
    let session
    if (r.sid != null) {
      if (!sessionId.test(r.sid)) return {status:'session'}
      const {summary} = await ctx.sessions.readSession({sessionId:r.sid,view:'summary'})
      session = summary.session
      if (session.kind!=='app' || session.sessionId!==r.sid || session.sourceServerId ||
          session.project?.projectId!==project.projectId || path.relative(r.cwd,session.workspacePath) || summary.archived)
        return {status:'session'}
      if (r.op==='inspect') return {status:summary.status,sid:r.sid}
      if (summary.status!=='idle') return {status:'busy'}
    }
    if (r.op!=='send' || typeof r.text!=='string' || !r.text.trim()) return {status:'invalid'}
    const input = {prompt:r.text,requestId:r.id}
    if (r.model) {
      const matches = (await ctx.models.list()).filter(m=>m.providerId===r.provider && m.modelId===r.model)
      if (matches.length!==1 || /[$]/.test(r.provider+r.model) || (r.effort && !/^[a-zA-Z0-9_-]+$/.test(r.effort)))
        return {status:'model'}
      input.model = r.provider+'/'+r.model+(r.effort ? '$'+r.effort : '')
    }
    if (!valid()) return {status:'expired'}
    submitted = true
    const result = session ? await ctx.sessions.sendToSession({...input,session}) :
      await ctx.sessions.createSession({...input,project})
    const sid = result.session?.sessionId
    const admission = session ? result.admission : result.firstInput
    if (result.requestId!==r.id || (session && sid!==r.sid)) return {status:'unknown'}
    if (admission==='rejected') return {status:'rejected',sid}
    if (admission!=='accepted' || !['queued','start_now'].includes(result.delivery) ||
        !sessionId.test(sid) || (!session && result.creation!=='created')) return {status:'unknown',sid}
    return {status:'accepted',sid}
  } catch (e) {
    return {status:submitted?'unknown':'unavailable',code:['not-granted','not-declared','incompatible','invalid-input','forbidden'].includes(e.code)?e.code:'host'}
  }
}

async function publish(file, data) {
  const tmp = file+'.'+randomUUID()+'.tmp'
  await fs.writeFile(tmp,JSON.stringify(data),{flag:'wx',mode:0o600})
  await fs.rename(tmp,file)
}

async function tick(ctx, id) {
  await publish(path.join(dir,'host.json'),{time:Date.now(),version:1,id})
  for (const name of await fs.readdir(dir)) {
    if (!/^[a-f0-9]{32}\.req$/.test(name) || active!==id) continue
    const file = path.join(dir,name)
    const claimed = file+'.claimed'
    try {
      await fs.rename(file,claimed)
    } catch {continue}
    try {
      const stat = await fs.lstat(claimed)
      if (!stat.isFile() || stat.size>4e6) continue
      const req = JSON.parse(await fs.readFile(claimed,'utf8'))
      if (req.id+'.req'!==name || req.host!==id) continue
      const result = await handle(ctx,req,()=>active===id)
      if (Date.now()<req.until) await publish(file+'.reply',result)
    } finally {
      await fs.unlink(claimed).catch(()=>{})
    }
  }
}

export async function activate(ctx) {
  await fs.mkdir(dir,{recursive:true,mode:0o700})
  const id = active = randomUUID()
  const loop = async () => {
    try { await tick(ctx,id) } catch {ctx.log.warn('本机投递检查失败')}
    if (active===id) timer=setTimeout(loop,700)
  }
  void loop()
}

export function deactivate() {
  active = null
  clearTimeout(timer)
}
