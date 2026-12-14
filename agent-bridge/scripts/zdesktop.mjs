// 调用用户已有的 Suian 库。使用宿主提供的系统投递形式，不冒充其他会话。
import path from 'node:path'
import os from 'node:os'
import {pathToFileURL} from 'node:url'
import {readFileSync} from 'node:fs'

const root=path.join(os.homedir(),'.zcode')
const plugins=path.join(root,'cli','plugins')
const source=process.env.BRIDGE_SUIAN_ROOT || path.join(plugins,'marketplaces','suian-zcode-plugins','suian-zcode-app-mcp')
const load=name=>import(pathToFileURL(path.join(source,name+'.mjs')).href)

async function main(r){
  const common=await load('common-client')
  common.setCommonLocation({installedPluginsPath:path.join(plugins,'installed_plugins.json')})
  const {createSessionController}=await load('control')
  const {createSessionReader}=await load('sessions')
  const reader=createSessionReader({indexDbPath:path.join(r.data,'v2','tasks-index.sqlite'),
    sessionDbPath:path.join(root,'cli','db','db.sqlite')})
  const ctrl=createSessionController({reader})
  const workspace_path=path.resolve(r.cwd)
  const project=reader.listProjects().projects.find(p=>p.roots.some(x=>x.is_primary && !path.relative(workspace_path,x.root_path)))
  const address = r.sid ? {sessionId:r.sid} : project ? {projectId:project.project_id} : {}
  const host=await common.connectHost({workspacePath:workspace_path,...address,timeoutMs:15000,handshakeTimeoutMs:6000})
  try{
    if(path.relative(host.workspacePath,workspace_path))return {status:'workspace'}
    if(r.op==='models'){
      const view=await host.call('model-selection','getView',[])
      return {status:'online',models:view.providers.flatMap(p=>p.models.map(m=>({
        provider:p.providerId,label:p.providerName||p.providerId,model:m.modelId,levels:m.config?.optionSpecs?.reasoningLevel?.values||[]
      })))}
    }
    if(r.sid){
      const snap=await host.call('zcode-task','getTaskSnapshot',[{taskId:r.sid,workspacePath:host.workspacePath,messageLimit:1}])
      if(snap?.meta?.taskId!==r.sid)return {status:'session'}
      if(r.op==='inspect')return {status:snap.meta.status,provider:snap.meta.provider,effort:snap.meta.thoughtLevel,model:snap.meta.model}
      if(r.model && ((snap.meta.model!==r.provider+"/"+r.model && (snap.meta.model!==r.model || snap.meta.provider!==r.provider)) || (r.effort && snap.meta.thoughtLevel!==r.effort)))return {status:'model'}
    }
    if(r.op==='check')return {status:'online'}
  } finally {host.close()}
  submitting=true
  const args={workspace_path,message:r.text}
  const res=r.sid ? await ctrl.sendMessage({...args,session_id:r.sid,delivery_mode:'queue'}) :
    await ctrl.startSession({...args,project_id:project?.project_id,projectNavigation:!!project,
      model:r.model?{provider_id:r.provider,model_id:r.model,reasoning_level:r.effort||undefined}:undefined})
  return {status:res.delivery_status,sid:res.session_id}
}

let submitting=false
try{ console.log(JSON.stringify(await main(JSON.parse(readFileSync(0,'utf8'))))) }
catch(e){
  console.log(JSON.stringify({status:submitting?'unknown':e.reasonCode==='gateway_desktop_offline'?'offline':'unavailable',sid:e.partial_result?.session_id,code:e.code||e.reasonCode||e.name,
    phase:e.diagnostic?.phase}))
}
