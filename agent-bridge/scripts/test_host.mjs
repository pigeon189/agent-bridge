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
