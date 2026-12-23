<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import { marked } from 'marked'
import { authFetch, login, verifyToken, clearToken } from './auth'

marked.setOptions({ breaks: true, gfm: true })

interface Source {
  type?: string
  name?: string
  text?: string
}

interface Message {
  role: 'user' | 'assistant'
  content: string
  sources: Source[]
  status: string
  meta: Record<string, any>
}

interface Session {
  session_id: string
  title?: string
}

interface Health {
  api?: string
  neo4j?: string
  [key: string]: any
}

const sessions = ref<Session[]>([])
const sessionId = ref<string>(localStorage.getItem('agent_session') || crypto.randomUUID())
localStorage.setItem('agent_session', sessionId.value)

const messages = ref<Message[]>([])
const input = ref<string>('')
const streaming = ref<boolean>(false)
const stage = ref<string>('')
const health = ref<Health | null>(null)
const listEl = ref<HTMLDivElement | null>(null)
const lastQuestion = ref<string>('')
const failed = ref<boolean>(false)

/* ---------- 鉴权状态 ---------- */
const authed = ref<boolean>(false)
const authChecking = ref<boolean>(true)
const loginUser = ref<string>('')
const loginPass = ref<string>('')
const loginError = ref<string>('')
const loginBusy = ref<boolean>(false)

async function doLogin() {
  loginError.value = ''
  loginBusy.value = true
  try {
    await login(loginUser.value.trim(), loginPass.value)
    authed.value = true
    loginPass.value = ''
    await boot()
  } catch (e) {
    loginError.value = (e as Error).message || '登录失败'
  } finally {
    loginBusy.value = false
  }
}

function doLogout() {
  clearToken()
  authed.value = false
  messages.value = []
  sessions.value = []
}

/** 未登录/凭证失效（401）时统一回到登录页。 */
function handleUnauthorized() {
  clearToken()
  authed.value = false
  loginError.value = '登录已过期，请重新登录'
}

let controller: AbortController | null = null
let buffer = ''
let typing = false
let streamDone = false

const currentMessages = computed(() => messages.value)

function escapeHtml(str: string): string {
  return str.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

function renderMd(text: string): string {
  if (!text) return ''
  try {
    return marked.parse(escapeHtml(text)) as string
  } catch (e) {
    return escapeHtml(text)
  }
}

function scrollBottom() {
  nextTick(() => {
    if (listEl.value) listEl.value.scrollTop = listEl.value.scrollHeight
  })
}

/* ---------- 打字机：把流式 token 先入缓冲，再按固定节奏吐字 ---------- */
function pump(msg: Message) {
  if (typing) return
  typing = true
  const step = 2
  const tick = () => {
    if (buffer.length > 0) {
      const take = buffer.slice(0, step)
      buffer = buffer.slice(step)
      msg.content += take
      scrollBottom()
      setTimeout(tick, 16)
    } else if (!streamDone) {
      setTimeout(tick, 30)
    } else {
      typing = false
      streaming.value = false
      // 打字机把缓冲吐完之前不切 done：否则 done 一到模板就从纯文本
      // 切成 v-html 渲染全文，缓存命中时会「一口气」刷出整篇报告。
      if (msg.status === 'streaming') msg.status = 'done'
    }
  }
  tick()
}

/* ---------- SSE 解析 ---------- */
async function send(text: string) {
  if (!text.trim() || streaming.value) return
  const question = text.trim()
  lastQuestion.value = question
  failed.value = false
  input.value = ''
  stage.value = '正在连接…'

  messages.value.push({ role: 'user', content: question, sources: [], status: 'done', meta: {} })
  const reply: Message = { role: 'assistant', content: '', sources: [], status: 'streaming', meta: {} }
  messages.value.push(reply)
  scrollBottom()

  buffer = ''
  streamDone = false
  streaming.value = true
  controller = new AbortController()

  const run = async () => {
    const resp = await authFetch('/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question, session_id: sessionId.value, use_cache: true }),
      signal: controller!.signal
    })
    if (resp.status === 401) { handleUnauthorized(); return }
    if (!resp.ok || !resp.body) throw new Error('HTTP ' + resp.status)

    pump(reply)

    const reader = resp.body.getReader()
    const decoder = new TextDecoder('utf-8')
    let buf = ''
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      buf += decoder.decode(value, { stream: true })
      const chunks = buf.split('\n\n')
      buf = chunks.pop() || ''
      for (const chunk of chunks) {
        const evMatch = chunk.match(/^event:\s*(\w+)/m)
        const dataMatch = chunk.match(/^data:\s*(.*)$/m)
        if (!evMatch || !dataMatch) continue
        const ev = evMatch[1]
        let data: Record<string, any> = {}
        try { data = JSON.parse(dataMatch[1]) } catch (e) { continue }

        if (ev === 'stage') {
          stage.value = data.msg || ''
        } else if (ev === 'token') {
          buffer += data.text || ''
        } else if (ev === 'done') {
          reply.sources = data.sources || []
          reply.meta = {
            elapsed: data.elapsed_s,
            confidence: data.confidence,
            cached: data.cached,
            degraded: data.degraded,
            intent: data.intent
          }
          // 不在这里置 done：等 pump 把缓冲逐字吐完再切换渲染分支
          stage.value = ''
        } else if (ev === 'error') {
          reply.status = 'error'
          reply.content += (reply.content ? '\n\n' : '') + '⚠️ ' + (data.msg || '服务异常') 
          buffer = ''
        }
      }
    }
  }

  try {
    await run()
  } catch (e) {
    if (e instanceof Error && e.name === 'AbortError') {
      reply.status = 'interrupted'
      reply.content += (reply.content ? '\n\n' : '') + '_（已中断，可点击重连继续）_'
    } else {
      failed.value = true
      reply.status = 'error'
      reply.content += (reply.content ? '\n\n' : '') + `⚠️ 连接中断：${(e as Error).message}`
      reply.meta.error = (e as Error).message
    }
  } finally {
    streamDone = true
    stage.value = ''
    if (!typing) streaming.value = false
    scrollBottom()
    // 回答已写入后端历史，刷新会话列表让当前会话出现在侧栏
    loadSessions()
  }
}

function stop() {
  if (controller) controller.abort()
}

function retry() {
  if (!lastQuestion.value) return
  // 去掉上一条失败/中断的回答，重发同一问题
  const last = messages.value[messages.value.length - 1]
  if (last && last.role === 'assistant' && ['error', 'interrupted'].includes(last.status)) {
    messages.value.pop()
    const q = messages.value.pop()
    send(q ? q.content : lastQuestion.value)
  } else {
    send(lastQuestion.value)
  }
}

function newChat() {
  sessionId.value = crypto.randomUUID()
  localStorage.setItem('agent_session', sessionId.value)
  messages.value = []
  failed.value = false
}

async function loadSessions() {
  try {
    const r = await authFetch('/sessions')
    if (r.status === 401) { handleUnauthorized(); return }
    const d = await r.json()
    sessions.value = d.sessions || []
  } catch (e) { /* 服务未启动时静默 */ }
}

async function openSession(id: string) {
  // boot 的异步历史加载可能晚于用户提问返回；此时若覆盖 messages，
  // 会把正在打字机的消息替换成历史里的完整回答（表现为「一口气全文」）。
  if (streaming.value) return
  sessionId.value = id
  localStorage.setItem('agent_session', id)
  try {
    const r = await authFetch('/history/' + id)
    if (r.status === 401) { handleUnauthorized(); return }
    const d = await r.json()
    const list: Message[] = []
    // 后端存的是 {q, a, ts, meta} 成对结构，展开成一轮对话的两条消息
    for (const it of d.items || []) {
      if (it.q) list.push({ role: 'user', content: it.q, sources: [], status: 'done', meta: {} })
      list.push({
        role: 'assistant',
        content: it.a || '',
        sources: (it.meta && it.meta.sources) || [],
        status: 'done',
        meta: { confidence: it.meta && it.meta.confidence, cached: it.meta && it.meta.cached }
      })
    }
    messages.value = list
    scrollBottom()
  } catch (e) { messages.value = [] }
}

async function deleteSession(id: string, ev?: MouseEvent) {
  if (ev) ev.stopPropagation()
  if (!confirm('删除这个会话？删除后不可恢复')) return
  try {
    const r = await authFetch('/history/' + id, { method: 'DELETE' })
    if (r.status === 401) { handleUnauthorized(); return }
  } catch (e) {
    alert('删除失败：服务未响应')
    return
  }
  if (id === sessionId.value) newChat()
  await loadSessions()
}

async function checkHealth() {
  try {
    const r = await fetch('/api/health')
    health.value = await r.json()
  } catch (e) {
    health.value = { api: 'error' }
  }
}

/** 已登录后的数据加载。 */
async function boot() {
  await checkHealth()
  await loadSessions()
  if (sessionId.value) openSession(sessionId.value)
}

onMounted(async () => {
  authChecking.value = true
  const ok = await verifyToken()
  authed.value = ok
  authChecking.value = false
  if (ok) await boot()
})
</script>

<template>
  <!-- 登录态检查中 -->
  <div v-if="authChecking" class="auth-screen">
    <div class="auth-card">
      <div class="auth-spinner"></div>
      <p>正在校验登录状态…</p>
    </div>
  </div>

  <!-- 未登录：登录页 -->
  <div v-else-if="!authed" class="auth-screen">
    <div class="auth-card">
      <div class="auth-brand">
        <h1>智能导诊与用药助手</h1>
        <p>Neo4j 知识图谱 + LangGraph 编排</p>
      </div>
      <h2>登录</h2>
      <form @submit.prevent="doLogin">
        <label>用户名</label>
        <input v-model="loginUser" type="text" autocomplete="username" placeholder="演示账号：demo" />
        <label>密码</label>
        <input v-model="loginPass" type="password" autocomplete="current-password" placeholder="演示密码：demo123" />
        <p v-if="loginError" class="auth-error">{{ loginError }}</p>
        <button class="auth-submit" type="submit" :disabled="loginBusy || !loginUser.trim() || !loginPass">
          {{ loginBusy ? '登录中…' : '登录' }}
        </button>
      </form>
      <p class="auth-hint">演示账号 demo / demo123（JWT 鉴权，token 本地保存）</p>
    </div>
  </div>

  <!-- 已登录：主应用 -->
  <div v-else class="app">
    <aside class="sidebar">
      <div class="brand">
        <h1>智能导诊与用药助手</h1>
        <p>Neo4j 知识图谱 + LangGraph 编排</p>
      </div>
      <button class="new-btn" @click="newChat">＋ 新建对话</button>
      <div class="auth-bar">
        <span class="auth-user">👤 demo</span>
        <button class="logout-btn" @click="doLogout">退出</button>
      </div>
      <div class="section-title">历史会话</div>
      <div class="session-list">
        <div
          v-for="s in sessions"
          :key="s.session_id"
          class="session-item"
          :class="{ active: s.session_id === sessionId }"
          @click="openSession(s.session_id)"
        >
          <span class="session-title">{{ s.title || s.session_id }}</span>
          <button class="del-btn" title="删除会话" @click="deleteSession(s.session_id, $event)">×</button>
        </div>
        <p v-if="!sessions.length" class="empty">暂无会话记录</p>
      </div>
      <div class="status">
        <span class="dot" :class="health && health.api === 'ok' ? 'ok' : 'bad'"></span>
        API {{ health ? health.api : '…' }} · 图谱 {{ health ? health.neo4j : '…' }}
      </div>
    </aside>

    <main class="main">
      <div class="chat" ref="listEl">
        <div v-if="!currentMessages.length" class="hero">
          <h2>描述你的症状，我会基于知识图谱给出可能疾病与处理建议</h2>
          <div class="tips">
            <span @click="send('最近总是口渴、多尿、体重下降，可能是什么病？')">口渴、多尿、体重下降</span>
            <span @click="send('反复头晕头痛，血压偏高怎么办？')">头晕头痛、血压偏高</span>
            <span @click="send('发热咳嗽咽痛三天了，需要吃什么药？')">发热咳嗽咽痛</span>
          </div>
          <p class="disclaimer">本系统仅用于健康科普与就诊参考，不构成诊断结论</p>
        </div>

        <div v-for="(m, i) in currentMessages" :key="i" class="msg" :class="m.role">
          <div class="bubble">
            <div v-if="m.role === 'user'" class="plain">{{ m.content }}</div>
            <div v-else class="md" v-html="renderMd(m.content)"></div>

            <div v-if="m.role === 'assistant' && m.status === 'streaming' && stage" class="stage">
              <span class="pulse"></span>{{ stage }}
            </div>

            <div v-if="m.sources && m.sources.length" class="sources">
              <div class="sources-title">依据</div>
              <div v-for="(s, k) in m.sources" :key="k" class="source-item">
                <b>{{ s.type }}</b>
                <span>{{ s.name || s.text }}</span>
              </div>
            </div>

            <div v-if="m.meta && (m.meta.elapsed || m.meta.confidence)" class="meta">
              <span v-if="m.meta.elapsed">耗时 {{ m.meta.elapsed }}s</span>
              <span v-if="m.meta.confidence">置信度 {{ m.meta.confidence }}</span>
              <span v-if="m.meta.cached">缓存命中</span>
              <span v-if="m.meta.degraded" class="warn">降级模式</span>
            </div>

            <div v-if="m.status === 'interrupted' || m.status === 'error'" class="retry">
              <button @click="retry">重新连接</button>
            </div>
          </div>
        </div>
      </div>

      <div class="composer">
        <textarea
          v-model="input"
          placeholder="描述症状，例如：最近口渴、多尿、体重下降…（Enter 发送 / Shift+Enter 换行）"
          rows="2"
          @keydown.enter.exact.prevent="send(input)"
        ></textarea>
        <button v-if="!streaming" class="send" :disabled="!input.trim()" @click="send(input)">发送</button>
        <button v-else class="stop" @click="stop">停止</button>
      </div>
      <p class="hint">内容由模型结合知识图谱生成，仅供健康科普与就诊参考</p>
    </main>
  </div>
</template>
