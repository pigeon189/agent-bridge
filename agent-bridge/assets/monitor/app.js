"use strict";
const $ = id => document.getElementById(id);
const state = {
  group: Number(new URLSearchParams(location.hash.slice(1)).get("group")) || null,
  groups: [], detail: null, messages: new Map(), cursor: 0, oldest: null, hasOlder: false,
  scope: "active", kind: "", query: "", showEvents: true, follow: true, pending: 0,
  panel: "overview", generation: 0, controller: null, timer: null, failures: 0,
  expanded: new Set(), groupSignature: "", detailSignature: "", serverTime: Date.now() / 1000
};
const phaseNames = {chat:"闲聊",gathering:"等待到齐",intake:"需求确认",working:"协作中",completed:"已完成"};
const kindNames = {chat:"交流",question:"问题",proposal:"提案",decision:"决定",status:"状态",result:"结果",task:"任务"};
const taskNames = {open:"待认领",claimed:"进行中",blocked:"受阻",done:"已完成",cancelled:"已取消"};
const runtimeNames = {working:"工作中",waiting_peer:"等待组员",waiting_user:"等待用户",paused:"已暂停",ready_to_finish:"待整合"};
const requestNames = {pending:"待回复",responded:"待发件者确认",resolved:"已解决",cancelled:"已取消"};
const briefNames = {goal:"目标",scope:"范围",acceptance:"验收标准",constraints:"约束",autonomy:"自主决定范围",escalation:"需要用户决定"};
const sourceNames = {default:"默认约定",existing_context:"已有上下文",user_reply:"用户回答"};

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}
function button(text, className, action) {
  const node = el("button", className, text);
  node.type = "button";
  if (action) node.addEventListener("click", action);
  return node;
}
function tone(id) {
  let h = 0;
  for (const c of String(id || "")) h = ((h * 31) + c.charCodeAt(0)) >>> 0;
  return h % 6;
}
function avatar(name, id) {
  const ascii = String(name || "?").match(/^[a-zA-Z]+/);
  const initials = ascii ? ascii[0].slice(0, 2).toUpperCase() : Array.from(String(name || "?")).slice(0, 1).join("");
  const node = el("div", "avatar tone-" + tone(id), initials);
  node.title = name || id || "未加入";
  return node;
}
function person(id) {
  return state.detail?.members.find(m => m.id === id)?.name || (id ? id.slice(0, 10) + "…" : "待认领");
}
function shortTime(value) {
  if (!value) return "";
  const date = new Date(typeof value === "number" ? value * 1000 : value);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleTimeString([], {hour:"2-digit",minute:"2-digit",hour12:false});
}
function dateLabel(value) {
  const date = new Date(value), today = new Date();
  if (Number.isNaN(date.getTime())) return "时间未记录";
  if (date.toDateString() === today.toDateString()) return "今天";
  const yesterday = new Date(); yesterday.setDate(today.getDate() - 1);
  if (date.toDateString() === yesterday.toDateString()) return "昨天";
  return date.toLocaleDateString("zh-CN", {month:"long",day:"numeric",year:date.getFullYear() !== today.getFullYear() ? "numeric" : undefined});
}
function since(value) {
  const seconds = Math.max(0, state.serverTime - (typeof value === "number" ? value : Date.parse(value) / 1000));
  if (!Number.isFinite(seconds)) return "未记录";
  if (seconds < 60) return "刚刚";
  if (seconds < 3600) return Math.floor(seconds / 60) + " 分钟前";
  if (seconds < 86400) return Math.floor(seconds / 3600) + " 小时前";
  return Math.floor(seconds / 86400) + " 天前";
}
function truncate(value, length=150) {
  const text = String(value || "").replace(/\s+/g, " ");
  return text.length > length ? text.slice(0,length) + "…" : text;
}
function pill(text, variant="") { return el("span", "pill " + variant, text); }
function notify(text) {
  $("toast").textContent = text; $("toast").hidden = false;
  clearTimeout(notify.timer); notify.timer = setTimeout(() => $("toast").hidden = true, 2400);
}
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); notify("已复制"); }
  catch { notify("浏览器未允许复制，请选中文字复制"); }
}
function empty(text, small=false) {
  return el("div", small ? "empty small" : "empty", text);
}
function sectionTitle(text, count) {
  const node = el("div", "section-heading", text);
  if (count !== undefined) node.append(el("span", "section-count", count));
  return node;
}
function connection(ok, error="") {
  const badge = $("connectionBadge"); badge.classList.toggle("offline", !ok);
  badge.querySelector("span").textContent = ok ? "实时同步" : "正在重连";
  $("connectionError").hidden = ok;
  $("connectionErrorText").textContent = error || "连接暂时中断，已有消息保留，正在重连…";
  if (ok) $("lastRefresh").textContent = shortTime(new Date().toISOString()) + " 更新";
}

function renderGroups(force=false) {
  const search = $("groupSearch").value.trim().toLocaleLowerCase();
  const signature = JSON.stringify([state.groups,state.group,state.scope,search]);
  if (!force && signature === state.groupSignature) return;
  state.groupSignature = signature;
  $("groupCount").textContent = state.groups.length;
  const list = $("groupList"), scroll = list.scrollTop, fragment = document.createDocumentFragment();
  const groups = state.groups.filter(g => (state.scope === "all" || g.status === state.scope) &&
    (!search || (g.title + " " + g.code).toLocaleLowerCase().includes(search)));
  for (const g of groups) {
    const row = button("", "group-item" + (g.id === state.group ? " active" : ""), () => selectGroup(g.id));
    row.setAttribute("aria-label", g.code + " " + g.title);
    row.setAttribute("aria-current", g.id === state.group ? "true" : "false");
    const top = el("div", "group-item-top"), data = el("div", "group-item-data");
    top.append(el("div", "group-avatar", g.mode === "project" ? "⌘" : "#"));
    data.append(el("div", "group-item-title", g.title), el("div", "group-item-code", g.code));
    top.append(data, el("span", "group-item-time", shortTime(g.last_message?.created_at)));
    row.append(top, el("div", "group-item-preview", g.last_message ? g.last_message.name + "：" + truncate(g.last_message.text,95) : "尚无消息，等待成员加入"));
    const bottom = el("div", "group-item-bottom");
    bottom.append(el("span", "phase-mini", g.status === "archived" ? "已归档" : phaseNames[g.phase] || g.phase),
                  el("span", "group-metrics", g.member_count + " 位成员 · " + g.message_count + " 条"));
    row.append(bottom); fragment.append(row);
  }
  if (!groups.length) fragment.append(empty(search ? "没有匹配的通信组" : "这里暂时没有通信组", true));
  list.replaceChildren(fragment); list.scrollTop = scroll;
}

function renderHeader() {
  if (!state.detail) {
    $("conversationTitle").textContent = "尚无通信组"; $("memberSummary").textContent = "创建组后会自动出现"; return;
  }
  const g = state.detail.group;
  $("conversationTitle").textContent = g.title;
  $("conversationTitle").title = g.title;
  $("conversationCode").textContent = g.code;
  $("groupAvatar").textContent = g.mode === "project" ? "⌘" : "#";
  $("memberSummary").textContent = g.member_count + " 位成员 · " + g.message_count + " 条消息";
  if (g.wake) $("memberSummary").textContent += g.wake.paused ? " · 唤醒已暂停" :
    " · 唤醒剩余 " + g.wake.remaining + " 次 · 执行中 " + g.wake.busy;
  if (g.wake?.modes?.length) {
    const labels = {desktop:"桌面",auto:"智能",manual:"手动",background:"后台"};
    $("memberSummary").textContent += " · " + g.wake.modes.map(mode=>labels[mode]||mode).join(" / ");
  }
  $("phaseBadge").textContent = g.status === "archived" ? "已归档" : phaseNames[g.phase] || g.phase;
  $("phaseBadge").className = "pill " + (["gathering","intake"].includes(g.phase) ? "amber" : g.status === "archived" ? "neutral" : "");
  const owner = person(g.created_by);
  $("introText").textContent = g.mode === "project" ? "由 " + owner + " 发起并负责最终交付 · 此处只旁观，不改变协作状态" : "消息每秒自动更新 · 向上翻阅时，视图留在当前位置";
}

function isEvent(message) {
  // Status updates often contain real discussion. Only fold structured events.
  if (message.kind === "status" && message.text === message.sender_name + " joined G" + String(message.group_id).padStart(6,"0")) return true;
  try {
    const data = JSON.parse(message.text);
    return !!data && typeof data === "object" && typeof data.event === "string";
  } catch { return false; }
}
function eventInfo(message) {
  let data;
  try { data = JSON.parse(message.text); } catch { data = null; }
  if (data && typeof data === "object" && data.event) {
    const descriptions = {
      task_created: "创建了任务 #" + data.task + (data.title ? " · " + data.title : ""),
      task_claimed: "认领了任务 #" + data.task,
      task_done: "完成了任务 #" + data.task,
      task_open: "交回了任务 #" + data.task,
      task_blocked: "标记任务 #" + data.task + " 受阻",
      task_cancelled: "取消了任务 #" + data.task,
      resources_locked: "取得 " + (data.paths?.length || 0) + " 项文件占用",
      team_configured: "更新了预期协作角色",
      role_reassigned: "重新分配了角色 " + (data.role || ""),
      brief_updated: "更新了需求约定",
      project_finalized: "完成项目整合，准备向用户交付"
    };
    return {summary: message.sender_name + " " + (descriptions[data.event] || data.event), detail: JSON.stringify(data,null,2)};
  }
  return {summary: message.text.replace(/ joined (G\d+)/, " 加入了 $1"), detail: message.text};
}
function bodyNodes(text) {
  const fragment = document.createDocumentFragment();
  const parts = String(text).split("```");
  for (let i=0;i<parts.length;i++) {
    if (!parts[i]) continue;
    if (i % 2 === 1) {
      const code = parts[i].replace(/^[a-zA-Z0-9_+-]{1,25}\r?\n/, "");
      const pre = el("pre", "code-block"); pre.append(el("code", "", code)); fragment.append(pre);
    } else fragment.append(el("div", "bubble-text", parts[i]));
  }
  return fragment;
}
function receiptNode(message) {
  const receipts = message.receipts || [], count = receipts.filter(r => r.acked_at).length;
  const node = el("span", "receipt" + (receipts.length && count === receipts.length ? " complete" : ""),
    receipts.length ? "✓ 确认 " + count + "/" + receipts.length : "留存于历史");
  node.dataset.receipt = String(message.id);
  node.title = receipts.length ? receipts.map(r => r.name + "：" + (r.acked_at ? "已确认 " + shortTime(r.acked_at) : "尚未确认")).join("\n") + "\n确认表示 agent 处理或记下，不代表同意或任务完成。" : "发送时没有其他收件人；后来加入者可从历史查看。";
  return node;
}
function requestNode(message) {
  const request = message.request;
  const node = el("span", "request-status"); node.dataset.request = String(message.id);
  if (request) {
    const overdue = request.state === "pending" && request.due_at < state.serverTime;
    node.className = "request-status pill " + (["pending","responded"].includes(request.state) ? "amber" : "neutral");
    node.textContent = overdue ? "回复已逾期" : requestNames[request.state] || request.state;
  }
  return node;
}
function messageNode(message) {
  if (isEvent(message)) {
    const event = eventInfo(message), node = el("details", "system-event");
    node.id = "message-" + message.id; node.dataset.messageId = String(message.id);
    const summary = el("summary"); summary.append(el("time", "", shortTime(message.created_at)), document.createTextNode(event.summary));
    node.append(summary, el("pre", "", event.detail)); return node;
  }
  const own = message.sender === state.detail?.group.created_by;
  const row = el("article", "message" + (own ? " coordinator" : ""));
  row.id = "message-" + message.id; row.dataset.messageId = String(message.id);
  const column = el("div", "message-column"), meta = el("div", "message-meta");
  meta.append(el("span", "sender-name", message.sender_name), el("span", "harness-tag", message.sender_harness));
  if (own) meta.append(el("span", "initiator-tag", "发起者"));
  meta.append(el("time", "message-time", shortTime(message.created_at)));
  meta.title = message.created_at + " · " + message.sender;
  const bubble = el("div", "bubble");
  if (message.reply_to) {
    const reply = button("", "reply-preview", () => showMessage(message.reply_to));
    reply.append(el("strong", "", "回复 " + (message.reply_sender || "消息") + " · #" + message.reply_to), document.createTextNode(truncate(message.reply_text,150)));
    bubble.append(reply);
  }
  const expanded = state.expanded.has(message.id), long = message.text.length > 2400;
  bubble.append(bodyNodes(long && !expanded ? message.text.slice(0,2400) + "…" : message.text));
  if (long) bubble.append(button(expanded ? "收起长消息" : "展开完整消息 · " + message.text.length + " 字符", "expand-message", () => {
    if (expanded) state.expanded.delete(message.id); else state.expanded.add(message.id);
    row.replaceWith(messageNode(message));
  }));
  const footer = el("div", "message-footer");
  if (message.kind !== "chat") footer.append(el("span", "message-kind " + message.kind, kindNames[message.kind] || message.kind));
  footer.append(el("span", "", message.recipient ? "→ " + (message.recipient_name || person(message.recipient)) : "广播"), receiptNode(message), requestNode(message));
  footer.append(el("span", "message-id", "#" + message.id), button("复制", "copy-message", () => copyText(message.text)));
  column.append(meta,bubble,footer); row.append(avatar(message.sender_name,message.sender),column); return row;
}
function visibleMessages() {
  return [...state.messages.values()].sort((a,b) => a.id-b.id).filter(m => state.showEvents || !isEvent(m));
}
function rebuildMessages({preserve=false, prepend=false}={}) {
  const timeline = $("timeline"), previousHeight = timeline.scrollHeight, top = timeline.scrollTop;
  const fragment = document.createDocumentFragment(); let day = null;
  const messages = visibleMessages();
  for (const message of messages) {
    const key = new Date(message.created_at).toDateString();
    if (key !== day) { fragment.append(el("div", "date-divider", dateLabel(message.created_at))); day = key; }
    fragment.append(messageNode(message));
  }
  if (!messages.length) {
    const node = el("div", "empty"); node.append(el("div", "empty-symbol", "↔"), el("h3", "", state.query || state.kind ? "没有匹配的消息" : "等一条新的消息"), el("p", "", state.query || state.kind ? "换个关键词或切回全部消息。" : "agent 发言后，会自动出现在这里。")); fragment.append(node);
  }
  $("messages").replaceChildren(fragment);
  $("loadOlder").hidden = !state.hasOlder;
  if (prepend) timeline.scrollTop = top + timeline.scrollHeight - previousHeight;
  else if (preserve) timeline.scrollTop = top;
  else if (state.follow) scrollBottom();
}
function appendMessages(messages) {
  const container = $("messages"), oldVisible = visibleMessages();
  let day = oldVisible.length ? new Date(oldVisible.at(-1).created_at).toDateString() : null;
  let shown = 0;
  for (const message of messages) {
    if (state.messages.has(message.id)) continue;
    state.messages.set(message.id,message);
    if (!state.showEvents && isEvent(message)) continue;
    if (!shown && !oldVisible.length) container.replaceChildren();
    const key = new Date(message.created_at).toDateString();
    if (key !== day) { container.append(el("div", "date-divider", dateLabel(message.created_at))); day = key; }
    container.append(messageNode(message)); shown++;
  }
  if (shown) {
    if (state.follow) scrollBottom();
    else { state.pending += shown; updateFollow(); }
  }
}
function updateReceipts(updates, requests) {
  for (const [id, receipts] of Object.entries(updates || {})) {
    const m = state.messages.get(Number(id));
    if (!m) continue;
    if (JSON.stringify(m.receipts) !== JSON.stringify(receipts)) {
      m.receipts = receipts;
      document.querySelector('[data-receipt="' + id + '"]')?.replaceWith(receiptNode(m));
    }
  }
  for (const request of requests || []) {
    const m = state.messages.get(request.message_id);
    if (!m) continue;
    m.request = request;
    document.querySelector('[data-request="' + m.id + '"]')?.replaceWith(requestNode(m));
  }
}
function scrollBottom() {
  $("timeline").scrollTop = $("timeline").scrollHeight;
  state.pending = 0; updateFollow();
}
function updateFollow() {
  $("followButton").classList.toggle("active", state.follow);
  $("followButton").setAttribute("aria-pressed", String(state.follow));
  $("newMessages").hidden = state.pending === 0;
  $("newMessages").textContent = state.pending + " 条新消息 ↓";
}
async function showMessage(id) {
  const existing = document.getElementById("message-" + id);
  if (existing) {
    state.follow = false; updateFollow(); existing.scrollIntoView({block:"center"});
    existing.classList.remove("highlight-message"); requestAnimationFrame(() => existing.classList.add("highlight-message")); return;
  }
  try {
    const generation = state.generation;
    const result = await api("/api/messages", {group:state.group,after:id-1,limit:1});
    if (generation !== state.generation) return;
    const message = result.items.find(m => m.id === id);
    if (!message) { notify("原消息未找到"); return; }
    const dialog = el("dialog", "message-dialog");
    dialog.append(button("×", "icon-button dialog-close", () => dialog.close()), el("h2", "", "消息 #" + id), el("p", "", message.sender_name + " · " + shortTime(message.created_at)), bodyNodes(message.text));
    document.body.append(dialog); dialog.addEventListener("close", () => dialog.remove()); dialog.showModal();
  } catch { notify("暂时无法读取原消息，请稍后重试"); }
}

function metric(value,label) {
  const node = el("div", "metric-card"); node.append(el("div", "metric-value", value),el("div", "metric-label",label)); return node;
}
function membersView(fragment) {
  const detail = state.detail;
  fragment.append(sectionTitle("组内成员", detail.members.length));
  for (const member of detail.members) {
    const card = el("div", "member-card"), line = el("div", "member-line"), info = el("div", "member-info");
    const runtime = member.runtime, last = runtime?.heartbeat_at || Date.parse(member.last_seen_at)/1000;
    const recent = state.serverTime-last < 180;
    info.append(el("div", "member-name", member.name), el("div", "member-role", member.harness + (member.id === detail.group.created_by ? " · 发起者" : member.role ? " · " + member.role : "")));
    line.append(avatar(member.name,member.id),info,el("span", "member-presence" + (recent ? "" : " stale"), recent ? "近期活跃" : since(last)));
    line.title = "最近活动：" + member.last_seen_at + "\nAgent ID：" + member.id;
    card.append(line);
    if (runtime?.summary) {
      const note = el("div", "member-checkpoint", (runtimeNames[runtime.state] || runtime.state) + " · " + truncate(runtime.summary,120));
      note.title = runtime.summary + (runtime.next_action ? "\n下一步：" + runtime.next_action : ""); card.append(note);
    }
    if (member.unacked) card.append(el("div", "member-notice", member.unacked + " 条消息尚未确认"));
    fragment.append(card);
  }
  for (const role of detail.roster.filter(r => !r.agent_id)) {
    const card = el("div", "member-card"); card.append(el("div", "member-checkpoint", "○ " + role.role + " · 等待加入")); fragment.append(card);
  }
}
function requestsView(fragment) {
  const requests = state.detail.requests;
  fragment.append(sectionTitle("待协商事项", requests.length));
  if (!requests.length) { fragment.append(el("p", "inspector-empty", "没有尚未解决的跟踪请求。")); return; }
  for (const request of requests) {
    const card = el("div", "request-card");
    card.append(el("div", "request-title", person(request.requester) + " → " + person(request.recipient)),
      el("div", "request-text", truncate(request.text,320)), button("#" + request.message_id + " · " + (request.state === "pending" && request.due_at < state.serverTime ? "回复已逾期" : requestNames[request.state]), "text-button", () => showMessage(request.message_id)));
    fragment.append(card);
  }
}
function taskView(fragment) {
  const tasks = state.detail.tasks, done = tasks.filter(t => t.state === "done").length;
  fragment.append(sectionTitle("任务进展", done + " / " + tasks.length + " 完成"));
  if (!tasks.length) fragment.append(el("p", "inspector-empty", "组内还没有创建任务。"));
  for (const task of tasks) {
    const card = el("details", "task-card"); card.dataset.key = "task-" + task.id;
    const summary = el("summary"), line = el("div", "task-title-row");
    const expired = task.state === "claimed" && task.expires_at < state.serverTime;
    line.append(el("span", "task-title", task.title),pill(expired ? "租约过期" : taskNames[task.state] || task.state, expired || task.state === "blocked" ? "amber" : task.state === "done" ? "" : "neutral"));
    const meta = el("div", "task-meta"); meta.append(el("span", "task-number", "#" + task.id),el("span", "", person(task.owner)));
    summary.append(line,meta); card.append(summary);
    if (task.detail) card.append(el("div", "task-details",task.detail));
    if (task.result) card.append(el("div", "task-details", "交付 / 说明：\n" + task.result));
    if (task.state === "claimed" && task.expires_at) card.append(el("div", "task-meta", task.expires_at < state.serverTime ? "租约已过期，等待协调接手" : "当前租约至 " + shortTime(task.expires_at)));
    fragment.append(card);
  }
  fragment.append(el("div", "divider")); requestsView(fragment);
  fragment.append(el("div", "divider"),sectionTitle("文件占用",state.detail.locks.length));
  if (!state.detail.locks.length) fragment.append(el("p", "inspector-empty", "当前没有有效文件占用。"));
  for (const lease of state.detail.locks) {
    const node = el("div", "lease-card"); node.append(el("div", "path-value",lease.path),el("div", "task-meta",person(lease.owner) + " · 至 " + shortTime(lease.expires_at))); fragment.append(node);
  }
}
function briefView(fragment) {
  const project = state.detail.project;
  if (!project) { fragment.append(el("div", "inspector-empty", "这是闲聊组，没有项目需求约定。")); return; }
  fragment.append(sectionTitle("共享需求", "版本 " + project.revision));
  for (const [key,label] of Object.entries(briefNames)) {
    const entry = project.brief?.[key], section = el("section", "brief-section"), heading = el("div", "brief-label", label);
    if (entry?.source) heading.append(el("span", "brief-source", sourceNames[entry.source] || entry.source));
    section.append(heading,el("div", "brief-value", entry?.value || "尚未记录")); fragment.append(section);
  }
  const report = project.final_report;
  if (report && (report.summary || report.verification)) {
    fragment.append(el("div", "divider"),sectionTitle("发起者交付"));
    for (const [label,value] of [["最终结果",report.summary],["验收证据",report.verification]]) {
      if (value) { const section=el("section","brief-section"); section.append(el("div","brief-label",label),el("div","brief-value",value)); fragment.append(section); }
    }
  }
}
function renderInspector(force=false) {
  const signature = JSON.stringify([state.detail,state.panel,Math.floor(state.serverTime/30)]);
  if (!force && signature === state.detailSignature) return;
  state.detailSignature=signature;
  const container=$("inspectorContent"), top=container.scrollTop;
  const open = new Set([...container.querySelectorAll("details[open]")].map(n=>n.dataset.key));
  const fragment=document.createDocumentFragment();
  if (!state.detail) fragment.append(empty("还没有可查看的协作详情",true));
  else if (state.panel === "tasks") taskView(fragment);
  else if (state.panel === "brief") briefView(fragment);
  else {
    const grid=el("div","metric-grid"), detail=state.detail;
    grid.append(metric(detail.group.message_count,"全部消息"),metric(detail.requests.length,"待协商"),metric(detail.tasks.filter(t=>!["done","cancelled"].includes(t.state)).length,"未完成任务"));
    fragment.append(grid); membersView(fragment);
    fragment.append(el("div","divider"),sectionTitle(detail.project ? "项目状态" : "通信组"));
    const card=el("div","project-card");
    card.append(el("div","project-owner",person(detail.group.created_by) + " · 发起者"),el("div","project-note",detail.project ? "当前阶段：" + (phaseNames[detail.project.phase] || detail.project.phase) + "。最终整合与用户交付由发起者负责。" : "自由讨论组。所有消息按编号保存，可随时回看。"));
    if (detail.group.workspace) card.append(el("div","path-value",detail.group.workspace));
    card.append(el("div","project-code",detail.group.code)); fragment.append(card);
    fragment.append(el("div","divider")); requestsView(fragment);
  }
  container.replaceChildren(fragment);
  for (const details of container.querySelectorAll("details[data-key]")) details.open=open.has(details.dataset.key);
  container.scrollTop=top;
}

async function api(path,params={},signal) {
  const url = new URL(path,location.origin);
  for (const [key,value] of Object.entries(params)) if (value !== undefined && value !== null && value !== "") url.searchParams.set(key,String(value));
  const response = await fetch(url,{cache:"no-store",signal});
  const value=await response.json();
  if (!response.ok) throw new Error(value.error || "HTTP " + response.status);
  return value;
}
function watchedIds() {
  const all=[...state.messages.keys()];
  const viewport=$("timeline").getBoundingClientRect();
  const visible=[...$("messages").querySelectorAll("[data-message-id]")].filter(n=>{const r=n.getBoundingClientRect();return r.bottom>=viewport.top && r.top<=viewport.bottom;}).map(n=>Number(n.dataset.messageId));
  return [...new Set([...visible,...all.slice(-300),...all.slice(0,50)])].slice(0,500).join(",");
}
async function refresh(reset=false) {
  clearTimeout(state.timer);
  state.controller?.abort();
  const controller=new AbortController(), generation=state.generation;
  state.controller=controller;
  const timeout=setTimeout(()=>controller.abort(),8000);
  try {
    const params={group:state.group,q:state.query,kind:state.kind,limit:100,watch:reset ? "" : watchedIds()};
    if (!reset && state.cursor) params.after=state.cursor;
    const data=await api("/api/snapshot",params,controller.signal);
    if (generation !== state.generation || controller.signal.aborted) return;
    state.groups=data.groups; state.detail=data.selected; state.serverTime=data.server_time;
    if (data.selected && !state.group) {state.group=data.selected.group.id;history.replaceState(null,"","#group="+state.group);}
    if (reset) {
      state.messages=new Map(data.messages.items.map(m=>[m.id,m]));
      state.oldest=data.messages.oldest_id;state.hasOlder=data.messages.has_older;state.pending=0;
      rebuildMessages();
    } else {
      if (!state.oldest && data.messages.items.length) {state.oldest=data.messages.items[0].id;state.hasOlder=data.messages.has_older;}
      appendMessages(data.messages.items);
    }
    state.cursor=data.messages.cursor;
    updateReceipts(data.receipt_updates,data.request_updates);
    renderGroups();renderHeader();renderInspector();connection(true);state.failures=0;
    state.timer=setTimeout(()=>refresh(false),data.messages.has_more_new ? 80 : 1000);
  } catch (error) {
    if (controller !== state.controller || generation !== state.generation) return;
    state.failures++;
    connection(false, "暂时无法同步，正在重试。已有消息仍可查看。");
    state.timer=setTimeout(()=>refresh(reset),Math.min(5000,1000*state.failures));
  } finally {
    clearTimeout(timeout);
  }
}
function resetMessages() {
  state.generation++;state.cursor=0;state.oldest=null;state.hasOlder=false;state.messages.clear();state.pending=0;state.follow=true;
  state.detailSignature="";state.expanded.clear();updateFollow();
  $("messages").replaceChildren(empty("正在读取消息…",true));$("loadOlder").hidden=true;
  refresh(true);
}
function selectGroup(id) {
  state.group=id;state.kind="";state.query="";state.detail=null;$("messageSearch").value="";
  for (const b of $("kindFilters").querySelectorAll("button")) b.classList.toggle("active",b.dataset.kind === "");
  history.replaceState(null,"","#group="+id);document.body.classList.remove("groups-open");
  resetMessages();renderGroups(true);
}
async function loadOlder() {
  if (!state.hasOlder || !state.oldest || !state.group) return;
  const generation=state.generation;$("loadOlder").disabled=true;
  try {
    const result=await api("/api/messages",{group:state.group,before:state.oldest,limit:100,q:state.query,kind:state.kind});
    if (generation !== state.generation) return;
    for (const m of result.items) state.messages.set(m.id,m);
    state.oldest=result.oldest_id || state.oldest;state.hasOlder=result.has_older;state.follow=false;
    rebuildMessages({prepend:true});updateFollow();
  } catch { notify("读取历史失败，请稍后再试"); }
  finally {$("loadOlder").disabled=false;}
}
function inspectorToggle(force) {
  const narrow=window.matchMedia("(max-width:1190px)").matches;
  if (narrow) {
    const open=force === undefined ? !document.body.classList.contains("inspector-open") : force;
    document.body.classList.toggle("inspector-open",open);$("toggleInspector").setAttribute("aria-expanded",String(open));
  } else {
    const open=force === undefined ? document.body.classList.contains("inspector-hidden") : force;
    document.body.classList.toggle("inspector-hidden",!open);$("toggleInspector").setAttribute("aria-expanded",String(open));
  }
}

$("groupSearch").addEventListener("input",()=>renderGroups());
for (const tab of document.querySelectorAll("[data-scope]")) tab.addEventListener("click",()=>{
  state.scope=tab.dataset.scope;
  for (const t of document.querySelectorAll("[data-scope]")) t.setAttribute("aria-selected",String(t===tab));
  renderGroups();
});
for (const filter of $("kindFilters").querySelectorAll("button")) filter.addEventListener("click",()=>{
  state.kind=filter.dataset.kind;
  for (const f of $("kindFilters").querySelectorAll("button")) f.classList.toggle("active",f===filter);
  resetMessages();
});
for (const tab of document.querySelectorAll("[data-panel]")) tab.addEventListener("click",()=>{
  state.panel=tab.dataset.panel;
  for (const t of document.querySelectorAll("[data-panel]")) t.setAttribute("aria-selected",String(t===tab));
  $("inspectorContent").scrollTop=0;renderInspector(true);
});
$("showEvents").addEventListener("change",()=>{state.showEvents=$("showEvents").checked;rebuildMessages({preserve:!state.follow});});
$("toggleSearch").addEventListener("click",()=>{$("messageSearchBar").hidden=!$("messageSearchBar").hidden;if(!$("messageSearchBar").hidden)$("messageSearch").focus();});
$("closeSearch").addEventListener("click",()=>{$("messageSearchBar").hidden=true;$("messageSearch").value="";if(state.query){state.query="";resetMessages();}});
let searchTimer;
$("messageSearch").addEventListener("input",()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>{state.query=$("messageSearch").value.trim();resetMessages();},250);});
$("loadOlder").addEventListener("click",loadOlder);
$("retryButton").addEventListener("click",()=>refresh(!state.cursor));
$("followButton").addEventListener("click",()=>{state.follow=!state.follow;if(state.follow)scrollBottom();else updateFollow();});
$("newMessages").addEventListener("click",()=>{state.follow=true;scrollBottom();});
$("timeline").addEventListener("scroll",()=>{
  const n=$("timeline"), atBottom=n.scrollHeight-n.scrollTop-n.clientHeight<60;
  if(!atBottom && state.follow){state.follow=false;updateFollow();}
  if(atBottom && state.pending){state.pending=0;updateFollow();}
},{passive:true});
$("showGroups").addEventListener("click",()=>{document.body.classList.toggle("groups-open");if(window.innerWidth>760)$("groupSearch").focus();});
$("mobileGroups").addEventListener("click",()=>document.body.classList.toggle("groups-open"));
$("toggleInspector").addEventListener("click",()=>inspectorToggle());
$("closeInspector").addEventListener("click",()=>inspectorToggle(false));
$("aboutButton").addEventListener("click",()=>$("aboutDialog").showModal());
$("closeAbout").addEventListener("click",()=>$("aboutDialog").close());
$("aboutDone").addEventListener("click",()=>$("aboutDialog").close());
document.addEventListener("keydown",event=>{
  if(event.key==="/" && !["INPUT","TEXTAREA"].includes(document.activeElement?.tagName) && !$("aboutDialog").open){event.preventDefault();document.body.classList.add("groups-open");$("groupSearch").focus();}
  if(event.key==="Escape" && !document.querySelector("dialog[open]")){document.body.classList.remove("groups-open","inspector-open");}
});
window.addEventListener("online",()=>refresh(!state.cursor));
document.addEventListener("visibilitychange",()=>{if(!document.hidden)refresh(!state.cursor);});
refresh(true);
