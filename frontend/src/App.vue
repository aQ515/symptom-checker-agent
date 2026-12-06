<script setup>
import { computed, nextTick, onMounted, ref } from 'vue'
import { marked } from 'marked'

marked.setOptions({ breaks: true, gfm: true })

const sessions = ref([])
const sessionId = ref(localStorage.getItem('agent_session') || crypto.randomUUID())
localStorage.setItem('agent_session', sessionId.value)

const messages = ref([])
const input = ref('')
const streaming = ref(false)
const stage = ref('')
const health = ref(null)
const listEl = ref(null)
const lastQuestion = ref('')
const failed = ref(false)

let controller = null
let buffer = ''
let typing = false
let streamDone = false

const currentMessages = computed(() => messages.value)

function escapeHtml(str) {
  return str.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}

function renderMd(text) {
  if (!text) return ''
  try {
    return marked.parse(escapeHtml(text))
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
function pump(msg) {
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
    }
  }
  tick()
}

/* ---------- SSE 解析 ---------- */
async function send(text) {
  if (!text.trim() || streaming.value) return
  const question = text.trim()
  lastQuestion.value = question
  failed.value = false
  input.value = ''
  stage.value = '正在连接…'

  messages.value.push({ role: 'user', content: question })
  const reply = { role: 'assistant', content: '', sources: [], status: 'streaming', meta: {} }
  messages.value.push(reply)
  scrollBottom()

  buffer = ''
  streamDone = false
  streaming.value = true
  controller = new AbortController()

  const run = async () => {
    const resp = await fetch('/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ question, session_id: sessionId.value, use_cache: true }),
      signal: controller.signal
    })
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
        let data = {}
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
          reply.status = 'done'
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
    if (e.name === 'AbortError') {
      reply.status = 'interrupted'
      reply.content += (reply.content ? '\n\n' : '') + '_（已中断，可点击重连继续）_'
    } else {
      failed.value = true
      reply.status = 'error'
      reply.content += (reply.content ? '\n\n' : '') + `⚠️ 连接中断：${e.message}`
      reply.meta.error = e.message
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
    const r = await fetch('/sessions')
    const d = await r.json()
    sessions.value = d.sessions || []
  } catch (e) { /* 服务未启动时静默 */ }
}

async function openSession(id) {
  sessionId.value = id
  localStorage.setItem('agent_session', id)
  try {
    const r = await fetch('/history/' + id)
    const d = await r.json()
    const list = []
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

async function deleteSession(id, ev) {
  if (ev) ev.stopPropagation()
  if (!confirm('删除这个会话？删除后不可恢复')) return
  try {
    await fetch('/history/' + id, { method: 'DELETE' })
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

onMounted(async () => {
  await checkHealth()
  await loadSessions()
  if (sessionId.value) openSession(sessionId.value)
})
</script>

<template>
  <div class="app">
    <aside class="sidebar">
      <div class="brand">
        <h1>智能导诊与用药助手</h1>
        <p>Neo4j 知识图谱 + LangGraph 编排</p>
      </div>
      <button class="new-btn" @click="newChat">＋ 新建对话</button>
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
