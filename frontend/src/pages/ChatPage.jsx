import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  Bot,
  Building2,
  Cpu,
  FileText,
  FileUp,
  Loader2,
  MessageSquarePlus,
  Send,
  Sparkles,
  Trash2,
} from 'lucide-react'
import { apiRequest } from '../api/client'
import MarkdownMessage from '../components/MarkdownMessage'

const QUICK_PROMPTS = [
  'Which companies are available in the knowledge base?',
  'Analyze my active resume and suggest improvements',
  'Summarize my uploaded document',
  'Start a voice mock interview',
]

export default function ChatPage() {
  const [conversations, setConversations] = useState([])
  const [activeConv, setActiveConv] = useState(null)
  const [companies, setCompanies] = useState([])
  const [documents, setDocuments] = useState([])
  const [selectedCompanyId, setSelectedCompanyId] = useState('')
  const [selectedDocId, setSelectedDocId] = useState('')
  const [input, setInput] = useState('')
  const [sending, setSending] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [error, setError] = useState(null)
  const messagesEndRef = useRef(null)
  const docFileRef = useRef(null)
  const resumeFileRef = useRef(null)

  const loadBootstrap = useCallback(async () => {
    try {
      const [convList, compList, docList] = await Promise.all([
        apiRequest('/conversations'),
        apiRequest('/companies'),
        apiRequest('/documents'),
      ])
      setConversations(convList)
      setCompanies(compList)
      setDocuments(docList)
      if (convList.length > 0) {
        const detail = await apiRequest(`/conversations/${convList[0].id}`)
        setActiveConv(detail)
        setSelectedCompanyId(detail.active_company_id || '')
        setSelectedDocId(detail.active_document_id || '')
      }
    } catch (err) {
      setError(err.message)
    }
  }, [])

  useEffect(() => {
    loadBootstrap()
  }, [loadBootstrap])

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [activeConv?.messages?.length])

  const selectConversation = async (id) => {
    setError(null)
    try {
      const detail = await apiRequest(`/conversations/${id}`)
      setActiveConv(detail)
      setSelectedCompanyId(detail.active_company_id || '')
      setSelectedDocId(detail.active_document_id || '')
    } catch (err) {
      setError(err.message)
    }
  }

  const createNewConversation = async () => {
    setError(null)
    try {
      const created = await apiRequest('/conversations', {
        method: 'POST',
        body: JSON.stringify({
          title: 'New Placement Chat',
          active_company_id: selectedCompanyId || null,
          active_document_id: selectedDocId || null,
        }),
      })
      const detail = { ...created, messages: [] }
      setConversations((prev) => [created, ...prev])
      setActiveConv(detail)
      return detail
    } catch (err) {
      setError(err.message)
      return null
    }
  }

  const deleteConversation = async (id, e) => {
    e.stopPropagation()
    try {
      await apiRequest(`/conversations/${id}`, { method: 'DELETE' })
      const remaining = conversations.filter((c) => c.id !== id)
      setConversations(remaining)
      if (activeConv?.id === id) {
        if (remaining.length > 0) {
          await selectConversation(remaining[0].id)
        } else {
          setActiveConv(null)
        }
      }
    } catch (err) {
      setError(err.message)
    }
  }

  const handleContextChange = async (nextCompanyId, nextDocId) => {
    setSelectedCompanyId(nextCompanyId)
    setSelectedDocId(nextDocId)
    if (!activeConv) return
    try {
      await apiRequest(`/conversations/${activeConv.id}`, {
        method: 'PATCH',
        body: JSON.stringify({
          active_company_id: nextCompanyId || null,
          active_document_id: nextDocId || null,
        }),
      })
    } catch {
      // non-fatal context sync error
    }
  }

  const handleSend = async (textOverride) => {
    const content = (textOverride ?? input).trim()
    if (!content || sending) return
    setError(null)
    setSending(true)
    if (!textOverride) setInput('')

    try {
      let targetConv = activeConv
      if (!targetConv) {
        targetConv = await createNewConversation()
        if (!targetConv) return
      }

      const res = await apiRequest(`/conversations/${targetConv.id}/messages`, {
        method: 'POST',
        body: JSON.stringify({
          content,
          active_company_id: selectedCompanyId || null,
          active_document_id: selectedDocId || null,
        }),
      })

      setActiveConv((prev) => ({
        ...res.conversation,
        messages: [...(prev?.messages || []), res.user_message, res.assistant_message],
      }))
      setConversations((prev) => [
        res.conversation,
        ...prev.filter((c) => c.id !== res.conversation.id),
      ])
    } catch (err) {
      setError(err.message)
    } finally {
      setSending(false)
    }
  }

  const handleQuickUpload = async (type, file) => {
    if (!file) return
    setUploading(true)
    setError(null)
    try {
      const formData = new FormData()
      if (type === 'document') {
        formData.append('title', file.name.replace(/\.pdf$/i, ''))
      }
      formData.append('file', file)
      if (type === 'document') {
        const res = await apiRequest('/documents/upload', { method: 'POST', body: formData })
        setDocuments((prev) => [res.document, ...prev.filter((d) => d.id !== res.document.id)])
        await handleContextChange(selectedCompanyId, res.document.id)
      } else {
        await apiRequest('/resumes/upload', { method: 'POST', body: formData })
      }
    } catch (err) {
      setError(err.message)
    } finally {
      setUploading(false)
    }
  }

  return (
    <div className="flex h-[calc(100vh-3.5rem)] bg-canvas lg:h-screen">
      {/* Conversation threads sidebar */}
      <aside className="hidden w-64 shrink-0 flex-col border-r border-line bg-sidebar md:flex">
        <div className="border-b border-line p-3">
          <button
            type="button"
            onClick={createNewConversation}
            className="cm-btn-primary flex w-full items-center justify-center gap-2 rounded-xl px-3 py-2 text-xs"
          >
            <MessageSquarePlus className="h-4 w-4" />
            New Placement Chat
          </button>
        </div>
        <div className="flex-1 space-y-1 overflow-y-auto p-2">
          {conversations.length === 0 ? (
            <p className="px-2 py-4 text-center text-xs text-ink-subtle">No conversations yet.</p>
          ) : (
            conversations.map((conv) => (
              <div
                key={conv.id}
                onClick={() => selectConversation(conv.id)}
                className={`group flex cursor-pointer items-center justify-between rounded-xl px-3 py-2 text-xs transition ${
                  activeConv?.id === conv.id
                    ? 'cm-nav-active'
                    : 'border border-transparent text-ink-muted hover:bg-surface/65 hover:text-ink'
                }`}
              >
                <span className="truncate">{conv.title}</span>
                <button
                  type="button"
                  onClick={(e) => deleteConversation(conv.id, e)}
                  className="ml-2 hidden rounded p-1 text-ink-subtle transition hover:bg-input hover:text-rose-400 group-hover:block"
                  title="Delete chat"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>
            ))
          )}
        </div>
      </aside>

      {/* Main Chat Pane */}
      <section className="flex min-w-0 flex-1 flex-col bg-canvas">
        {/* Context bar */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-sidebar/75 px-4 py-2.5">
          <div className="flex flex-wrap items-center gap-2">
            <div className="flex items-center gap-1.5 rounded-xl border border-line-strong bg-input px-2.5 py-1.5 text-xs focus-within:border-accent">
              <Building2 className="h-3.5 w-3.5 text-accent-light" />
              <select
                value={selectedCompanyId}
                onChange={(e) => handleContextChange(e.target.value, selectedDocId)}
                className="bg-transparent text-ink focus:outline-none"
              >
                <option value="">Any Company</option>
                {companies.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            </div>

            <div className="flex items-center gap-1.5 rounded-xl border border-line-strong bg-input px-2.5 py-1.5 text-xs focus-within:border-accent">
              <FileText className="h-3.5 w-3.5 text-amber-300" />
              <select
                value={selectedDocId}
                onChange={(e) => handleContextChange(selectedCompanyId, e.target.value)}
                className="max-w-[180px] bg-transparent text-ink focus:outline-none"
              >
                <option value="">No Active PDF</option>
                {documents.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.title}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <input
              ref={resumeFileRef}
              type="file"
              accept=".pdf"
              className="hidden"
              onChange={(e) => handleQuickUpload('resume', e.target.files?.[0])}
            />
            <input
              ref={docFileRef}
              type="file"
              accept=".pdf"
              className="hidden"
              onChange={(e) => handleQuickUpload('document', e.target.files?.[0])}
            />
            <button
              type="button"
              disabled={uploading}
              onClick={() => resumeFileRef.current?.click()}
              className="cm-btn-secondary inline-flex items-center gap-1.5 rounded-xl px-2.5 py-1.5 text-xs"
            >
              <FileUp className="h-3.5 w-3.5 text-accent-light" />
              Upload Resume
            </button>
            <button
              type="button"
              disabled={uploading}
              onClick={() => docFileRef.current?.click()}
              className="cm-btn-secondary inline-flex items-center gap-1.5 rounded-xl px-2.5 py-1.5 text-xs"
            >
              <FileUp className="h-3.5 w-3.5 text-amber-300" />
              Attach PDF
            </button>
          </div>
        </div>

        {/* Messages */}
        <div className="flex-1 space-y-5 overflow-y-auto p-4 sm:p-6">
          {!activeConv?.messages?.length ? (
            <div className="mx-auto mt-10 max-w-2xl text-center">
              <div className="cm-brand-badge mx-auto flex h-12 w-12 items-center justify-center rounded-2xl">
                <Bot className="h-6 w-6" />
              </div>
              <h2 className="mt-4 text-lg font-bold tracking-tight text-ink">
                CampusMind Unified Coordinator
              </h2>
              <p className="mt-1 text-xs text-ink-muted">
                Ask anything about campus placements. Deterministic rules handle lookups, math, and routing before invoking Groq AI.
              </p>
              <div className="mt-6 grid gap-2.5 sm:grid-cols-2">
                {QUICK_PROMPTS.map((q) => (
                  <button
                    key={q}
                    type="button"
                    onClick={() => handleSend(q)}
                    className="cm-card p-3.5 text-left text-xs text-ink-secondary transition hover:border-accent/55 hover:bg-surface-hover hover:text-ink"
                  >
                    {q}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            activeConv.messages.map((msg) => (
              <div
                key={msg.id}
                className={`mx-auto flex max-w-4xl ${
                  msg.role === 'user' ? 'justify-end' : 'justify-start'
                }`}
              >
                <div
                  className={`rounded-2xl px-4 py-3.5 ${
                    msg.role === 'user'
                      ? 'max-w-2xl border border-accent/35 bg-input text-ink'
                      : 'cm-card w-full max-w-3xl text-ink'
                  }`}
                >
                  {msg.role === 'assistant' && (
                    <div className="mb-2.5 flex flex-wrap items-center gap-2 text-[11px]">
                      <span className="rounded-md border border-line-strong bg-input px-2 py-0.5 font-semibold uppercase tracking-wide text-ink-secondary">
                        {msg.agent_used || 'coordinator'}
                      </span>
                      <span
                        className={`inline-flex items-center gap-1 rounded-md border px-2 py-0.5 font-medium ${
                          msg.used_llm
                            ? 'border-accent/35 bg-accent/15 text-accent-light'
                            : 'border-emerald-500/30 bg-emerald-500/15 text-emerald-300'
                        }`}
                      >
                        {msg.used_llm ? (
                          <>
                            <Sparkles className="h-3 w-3" /> Groq AI
                          </>
                        ) : (
                          <>
                            <Cpu className="h-3 w-3" /> 0 LLM (Deterministic)
                          </>
                        )}
                      </span>
                    </div>
                  )}

                  {msg.role === 'user' ? (
                    <p className="whitespace-pre-wrap text-sm leading-relaxed text-ink">
                      {msg.content}
                    </p>
                  ) : (
                    <MarkdownMessage content={msg.content} />
                  )}

                  {msg.role === 'assistant' && msg.metadata_json?.action?.path && (
                    <div className="mt-3">
                      <Link
                        to={msg.metadata_json.action.path}
                        state={msg.metadata_json.action}
                        className="inline-flex items-center gap-1.5 rounded-xl border border-accent/35 bg-accent/15 px-3 py-1.5 text-xs font-semibold text-accent-light transition hover:bg-accent/25"
                      >
                        Open Voice Interview Studio →
                      </Link>
                    </div>
                  )}

                  {msg.role === 'assistant' && msg.citations_json?.length > 0 && (
                    <details className="cm-panel mt-3 p-2.5 text-xs">
                      <summary className="cursor-pointer font-medium text-ink-secondary hover:text-ink">
                        Source Citations ({msg.citations_json.length})
                      </summary>
                      <div className="mt-2 space-y-2">
                        {msg.citations_json.map((cit, idx) => (
                          <div
                            key={idx}
                            className="border-t border-line pt-1.5 text-[11px] text-ink-muted"
                          >
                            <p className="font-semibold text-ink">
                              [{idx + 1}] {cit.title || cit.filename}
                              {cit.page_number ? ` — Page ${cit.page_number}` : ''}
                              {cit.similarity !== undefined
                                ? ` (${Math.round(cit.similarity * 100)}% match)`
                                : ''}
                            </p>
                            {cit.excerpt && (
                              <p className="mt-0.5 italic text-ink-muted">“{cit.excerpt}…”</p>
                            )}
                          </div>
                        ))}
                      </div>
                    </details>
                  )}
                </div>
              </div>
            ))
          )}
          <div ref={messagesEndRef} />
        </div>

        {/* Input bar */}
        <div className="border-t border-line bg-canvas p-4">
          <div className="mx-auto max-w-4xl">
            {error && (
              <div className="cm-alert-error mb-2.5 rounded-xl px-3.5 py-2 text-xs">{error}</div>
            )}
            <form
              onSubmit={(e) => {
                e.preventDefault()
                handleSend()
              }}
              className="flex items-center gap-2"
            >
              <input
                type="text"
                value={input}
                onChange={(e) => setInput(e.target.value)}
                placeholder="Ask about a company, your resume, an uploaded PDF, or start a mock interview..."
                className="cm-input flex-1 rounded-2xl px-4 py-3 text-sm"
              />
              <button
                type="submit"
                disabled={sending || !input.trim()}
                className="cm-btn-primary inline-flex items-center gap-2 rounded-2xl px-4 py-3 text-sm"
              >
                {sending ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Send className="h-4 w-4" />
                )}
                <span className="hidden sm:inline">Send</span>
              </button>
            </form>
          </div>
        </div>
      </section>
    </div>
  )
}
