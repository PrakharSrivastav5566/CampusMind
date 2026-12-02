import { useCallback, useEffect, useState } from 'react'
import { Download, FileText, FileUp, Loader2, Send, Sparkles, Trash2 } from 'lucide-react'
import { apiRequest, downloadPdf } from '../api/client'
import MarkdownMessage from '../components/MarkdownMessage'

export default function DocumentsPage() {
  const [documents, setDocuments] = useState([])
  const [selected, setSelected] = useState(null)
  const [uploading, setUploading] = useState(false)
  const [summarizing, setSummarizing] = useState(false)
  const [question, setQuestion] = useState('')
  const [asking, setAsking] = useState(false)
  const [qaResult, setQaResult] = useState(null)
  const [error, setError] = useState(null)

  const loadDocuments = useCallback(async (preferId) => {
    try {
      const list = await apiRequest('/documents')
      setDocuments(list)
      if (list.length > 0) {
        const match = preferId ? list.find((d) => d.id === preferId) : list[0]
        setSelected(match || list[0])
      } else {
        setSelected(null)
      }
    } catch (err) {
      setError(err.message)
    }
  }, [])

  useEffect(() => {
    loadDocuments()
  }, [loadDocuments])

  const handleUpload = async (file) => {
    if (!file) return
    setUploading(true)
    setError(null)
    try {
      const formData = new FormData()
      formData.append('title', file.name.replace(/\.pdf$/i, ''))
      formData.append('file', file)
      const res = await apiRequest('/documents/upload', { method: 'POST', body: formData })
      await loadDocuments(res.document.id)
    } catch (err) {
      setError(err.message)
    } finally {
      setUploading(false)
    }
  }

  const handleSummarize = async () => {
    if (!selected) return
    setSummarizing(true)
    setError(null)
    try {
      const res = await apiRequest(`/documents/${selected.id}/summarize`, { method: 'POST' })
      setSelected(res.document)
      setDocuments((prev) => prev.map((d) => (d.id === res.document.id ? res.document : d)))
    } catch (err) {
      setError(err.message)
    } finally {
      setSummarizing(false)
    }
  }

  const handleDownloadPdf = async () => {
    if (!selected) return
    setError(null)
    try {
      await downloadPdf(`/documents/${selected.id}/summary-pdf`, `${selected.title}_summary.pdf`)
    } catch (err) {
      setError(err.message)
    }
  }

  const handleAsk = async (e) => {
    e.preventDefault()
    if (!selected || !question.trim()) return
    setAsking(true)
    setError(null)
    try {
      const res = await apiRequest(`/documents/${selected.id}/ask`, {
        method: 'POST',
        body: JSON.stringify({ question }),
      })
      setQaResult(res)
    } catch (err) {
      setError(err.message)
    } finally {
      setAsking(false)
    }
  }

  const handleDelete = async (id) => {
    try {
      await apiRequest(`/documents/${id}`, { method: 'DELETE' })
      setQaResult(null)
      await loadDocuments()
    } catch (err) {
      setError(err.message)
    }
  }

  const summary = selected?.summary_json

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-ink">PDF & Document Workspace</h1>
          <p className="mt-1 text-sm text-ink-muted">
            PyMuPDF + Tesseract OCR extraction, pgvector Q&A with page citations, and ReportLab PDF summary export.
          </p>
        </div>

        <label className="cm-btn-primary inline-flex cursor-pointer items-center gap-2 rounded-xl px-4 py-2.5 text-xs">
          {uploading ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : (
            <FileUp className="h-4 w-4" />
          )}
          {uploading ? 'Processing & Indexing...' : 'Upload Placement PDF'}
          <input
            type="file"
            accept=".pdf"
            className="hidden"
            disabled={uploading}
            onChange={(e) => handleUpload(e.target.files?.[0])}
          />
        </label>
      </div>

      {error && <div className="cm-alert-error rounded-xl px-4 py-2.5 text-xs">{error}</div>}

      <div className="grid gap-6 lg:grid-cols-12">
        <div className="space-y-2 lg:col-span-4">
          {documents.length === 0 ? (
            <div className="cm-card p-6 text-center text-xs text-ink-muted">
              Upload placement circulars, job descriptions, or notice PDFs to ask questions and export concise summaries.
            </div>
          ) : (
            documents.map((doc) => (
              <div
                key={doc.id}
                onClick={() => {
                  setSelected(doc)
                  setQaResult(null)
                }}
                className={`flex cursor-pointer items-center justify-between rounded-xl border p-3.5 transition ${
                  selected?.id === doc.id
                    ? 'border-accent/60 bg-surface'
                    : 'border-line bg-surface/55 hover:border-line-hover hover:bg-surface'
                }`}
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <FileText className="h-4 w-4 shrink-0 text-amber-300" />
                    <p className="truncate text-sm font-semibold text-ink">{doc.title}</p>
                  </div>
                  <p className="mt-1 text-[11px] text-ink-muted">
                    {doc.page_count} page(s) • {Math.round(doc.file_size_bytes / 1024)} KB
                    {doc.ocr_used && ' • OCR applied'}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation()
                    handleDelete(doc.id)
                  }}
                  className="rounded-lg p-1.5 text-ink-subtle transition hover:bg-input hover:text-rose-400"
                >
                  <Trash2 className="h-4 w-4" />
                </button>
              </div>
            ))
          )}
        </div>

        {selected && (
          <div className="space-y-5 lg:col-span-8">
            <div className="cm-card p-6">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <h2 className="text-lg font-bold text-ink">{selected.title}</h2>
                  <p className="text-xs text-ink-muted">
                    {selected.original_filename} • {selected.page_count} page(s)
                    {selected.ocr_used ? ' (Tesseract OCR fallback used)' : ''}
                  </p>
                </div>
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    onClick={handleSummarize}
                    disabled={summarizing}
                    className="cm-btn-primary inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-xs"
                  >
                    {summarizing ? (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    ) : (
                      <Sparkles className="h-4 w-4" />
                    )}
                    {summary ? 'Refresh Summary' : 'Summarize Document'}
                  </button>
                  <button
                    type="button"
                    onClick={handleDownloadPdf}
                    className="cm-btn-secondary inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-xs"
                  >
                    <Download className="h-4 w-4 text-accent-light" />
                    Export Summary PDF
                  </button>
                </div>
              </div>

              {summary && (
                <div className="cm-panel mt-5 space-y-3 p-4 text-xs">
                  <p className="leading-relaxed text-ink-secondary">{summary.executive_summary}</p>
                  <div className="grid gap-2 text-ink-secondary sm:grid-cols-2">
                    <p>
                      <strong className="text-ink-muted">Eligibility:</strong>{' '}
                      {summary.eligibility_criteria || 'Not specified'}
                    </p>
                    <p>
                      <strong className="text-ink-muted">Package:</strong>{' '}
                      {summary.package_details || 'Not specified'}
                    </p>
                    <p>
                      <strong className="text-ink-muted">Dates:</strong>{' '}
                      {summary.important_dates?.join(', ') || 'Not specified'}
                    </p>
                    <p>
                      <strong className="text-ink-muted">Required Docs:</strong>{' '}
                      {summary.required_documents?.join(', ') || 'Not specified'}
                    </p>
                  </div>
                  {summary.key_notes?.length > 0 && (
                    <div>
                      <p className="font-semibold text-accent-light">Concise Notes</p>
                      <ul className="mt-1 list-disc space-y-1 pl-4 text-ink-secondary">
                        {summary.key_notes.map((n, i) => (
                          <li key={i}>{n}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              )}
            </div>

            <div className="cm-card p-6">
              <h3 className="text-sm font-semibold text-ink">Query Document</h3>
              <form onSubmit={handleAsk} className="mt-3 flex gap-2">
                <input
                  type="text"
                  value={question}
                  onChange={(e) => setQuestion(e.target.value)}
                  placeholder="Ask about eligibility, selection rounds, deadlines, packages, or required documents..."
                  className="cm-input flex-1 rounded-xl px-3.5 py-2 text-sm"
                />
                <button
                  type="submit"
                  disabled={asking || !question.trim()}
                  className="cm-btn-primary inline-flex items-center gap-1.5 rounded-xl px-4 py-2 text-sm"
                >
                  {asking ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Send className="h-4 w-4" />
                  )}
                  Ask
                </button>
              </form>

              {qaResult && (
                <div className="cm-panel mt-4 p-4">
                  <MarkdownMessage content={qaResult.answer} />
                  {qaResult.citations?.length > 0 && (
                    <div className="mt-3 border-t border-line pt-2 text-[11px] text-ink-muted">
                      Citations:{' '}
                      {qaResult.citations
                        .map(
                          (c, i) =>
                            `[${i + 1}] Page ${c.page_number || '?'}${c.section_title ? ` (${c.section_title})` : ''}`,
                        )
                        .join(' • ')}
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
