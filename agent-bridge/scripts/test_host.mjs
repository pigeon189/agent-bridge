import { test } from 'node:test'
import assert from 'node:assert/strict'
import {submit} from '../dsh-host/index.js'
import {randomUUID} from 'node:crypto'
import path from 'node:path'
const sid='session-'+randomUUID()
const cwd=process.cwd()
const req={sid,cwd,text:'ping',id:randomUUID(),until:Date.now()+30000}
const ctx={workspaceRegistry:{list:()=>[],resolveByPath:async()=>({path:cwd,id:'ws'})},
  sessionController:{list:async()=>({items:[{sessionId:sid,cwd}]}),create:async()=>({sessionId:sid}),
  prompt:async x=>{assert.equal(x.sessionId,sid);assert.equal(x.mode,'followup')}}}
test('未分组会话检查目录',async()=>assert.equal((await submit(ctx,req)).status,'accepted'))
test('拒绝错误的目录',async()=>assert.rejects(submit(ctx,{...req,cwd:path.dirname(cwd)}),/workspace/))
test('新会话提交',async()=>assert.equal((await submit(ctx,{...req,sid:null})).sid,sid))
test('过期不投递',async()=>assert.rejects(submit(ctx,{...req,until:1}),/expired/))
import {handle} from '../zcode-market/host/index.mjs'

function mockZCode() {
  const project={kind:'app',projectId:'project'}
  const session={kind:'app',project,sessionId:'sess_demo',workspacePath:cwd}
  const input={op:'send',text:'测试',cwd,projectId:'project',model:'example/model',provider:'lab',
    effort:'max',id:randomUUID(),until:Date.now()+10000}
  const summary={status:'idle',session}
  const calls=[]
  const receive=async data=>{
    calls.push(data)
    return {requestId:data.requestId,session,delivery:'start_now',creation:'created',firstInput:'accepted',admission:'accepted'}
  }
  const api={sessions:{listProjects:async()=>({projects:[{project}]}),
    readSession:async()=>({summary}),createSession:receive,sendToSession:receive},
    models:{list:async()=>[{providerId:'lab',modelId:'example/model',providerName:'实验'}]}}
  return {api,input,calls,summary}
}

test('ZCode 新建时使用原生项目、模型和思考档位',async()=>{
  const {api,input,calls}=mockZCode()
  assert.deepEqual(await handle(api,input),{status:'accepted',sid:'sess_demo'})
  assert.deepEqual(calls,[{prompt:input.text,project:{kind:'app',projectId:'project'},requestId:input.id,model:'lab/example/model$max'}])
})
test('ZCode 续话复核宿主会话，不重复发送',async()=>{
  const {api,input,calls,summary}=mockZCode()
  const result=await handle(api,{...input,sid:'sess_demo'})
  assert.equal(result.status,'accepted')
  assert.equal(calls.length,1)
  assert.equal(calls[0].session,summary.session)
})
test('ZCode 未授权和目录错误不投递',async()=>{
  const {api,input,calls,summary}=mockZCode()
  summary.session.workspacePath=path.dirname(cwd)
  assert.equal((await handle(api,{...input,sid:'sess_demo'})).status,'session')
  assert.equal((await handle(api,{...input,projectId:'wrong'})).status,'workspace')
  api.sessions.listProjects=async()=>{throw Object.assign(new Error(),{code:'not-granted'})}
  assert.deepEqual(await handle(api,input),{status:'unavailable',code:'not-granted'})
  assert.equal(calls.length,0)
})
test('ZCode 忙碌、过期、模型不一致不投递',async()=>{
  const {api,input,calls,summary}=mockZCode()
  summary.status='running'
  assert.equal((await handle(api,{...input,sid:'sess_demo'})).status,'busy')
  assert.equal((await handle(api,{...input,until:1})).status,'expired')
  assert.equal((await handle(api,{...input,provider:'other'})).status,'model')
  assert.equal(calls.length,0)
})
test('ZCode 提交后丢失回执禁止重试',async()=>{
  const {api,input}=mockZCode()
  api.sessions.createSession=async()=>{throw new Error('timeout')}
  assert.equal((await handle(api,input)).status,'unknown')
  api.sessions.createSession=async()=>({requestId:'wrong',firstInput:'accepted'})
  assert.equal((await handle(api,input)).status,'unknown')
})
test('ZCode 列出模型无需创建会话',async()=>{
  const {api,input,calls}=mockZCode()
  const result=await handle(api,{...input,op:'models'})
  assert.equal(result.models[0].model,'example/model')
  assert.equal(calls.length,0)
})
