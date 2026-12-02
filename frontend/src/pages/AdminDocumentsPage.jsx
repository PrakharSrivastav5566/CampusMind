import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  AlertTriangle,
  Building2,
  Check,
  CheckCircle2,
  Clock,
  ExternalLink,
  FileUp,
  Loader2,
  Pencil,
  RefreshCw,
  RotateCw,
  Search,
  ShieldCheck,
  Trash2,
  Upload,
  X,
} from 'lucide-react'
import { apiRequest, openAuthorizedPdf } from '../api/client'

function formatBytes(bytes) {
  if (!bytes && bytes !== 0) return '—'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
}

function StatusBadge({ status, error }) {
  if (status === 'indexed') {
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/15 px-2.5 py-0.5 text-[11px] font-medium text-emerald-300">
        <CheckCircle2 className="h-3 w-3" />
        Indexed
      </span>
    )
  }
  if (status === 'processing' || status === 'pending') {
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/30 bg-amber-500/15 px-2.5 py-0.5 text-[11px] font-medium text-amber-300">
        <Loader2 className="h-3 w-3 animate-spin" />
        {status === 'pending' ? 'Queued' : 'Processing'}
      </span>
    )
  }
  return (
    <span
      title={error || 'Processing failed'}
      className="inline-flex items-center gap-1 rounded-full border border-rose-500/30 bg-rose-500/15 px-2.5 py-0.5 text-[11px] font-medium text-rose-300"
    >
      <AlertTriangle className="h-3 w-3" />
      Failed
    </span>
  )
}

export default function AdminDocumentsPage() {
  const [companies, setCompanies] = useState([])
  const [documents, setDocuments] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [notice, setNotice] = useState(null)

  // Upload form state
  const [uploadCompanyId, setUploadCompanyId] = useState('')
  const [uploadTitle, setUploadTitle] = useState('')
  const [uploadFile, setUploadFile] = useState(null)
  const [backgroundMode, setBackgroundMode] = useState(false)
  const [uploading, setUploading] = useState(false)
  const uploadInputRef = useRef(null)

  // Filter state
  const [filterCompanyId, setFilterCompanyId] = useState('')
  const [filterStatus, setFilterStatus] = useState('')
  const [searchQuery, setSearchQuery] = useState('')

  // Row edit / busy state
  const [editingId, setEditingId] = useState(null)
  const [editForm, setEditForm] = useState({ title: '', company_id: '' })
  const [busyDocId, setBusyDocId] = useState(null)

  const loadData = useCallback(async ({ silent = false } = {}) => {
    if (!silent) setLoading(true)
    try {
      const [compList, docList] = await Promise.all([
        apiRequest('/companies'),
        apiRequest('/companies/admin/documents'),
      ])
      setCompanies(compList)
      setDocuments(docList)
      setUploadCompanyId((prev) => prev || (compList[0]?.id ?? ''))
    } catch (err) {
      setError(err.message)
    } finally {
      if (!silent) setLoading(false)
    }
  }, [])

  useEffect(() => {
    loadData()
  }, [loadData])

  // Auto-poll while any document is pending or processing
  const hasActiveJobs = useMemo(
    () => documents.some((d) => d.processing_status === 'pending' || d.processing_status === 'processing'),
    [documents],
  )

  useEffect(() => {
    if (!hasActiveJobs) return undefined
    const timer = setInterval(() => {
      loadData({ silent: true })
    }, 2000)
    return () => clearInterval(timer)
  }, [hasActiveJobs, loadData])

  const filteredDocs = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    return documents.filter((doc) => {
      if (filterCompanyId && doc.company_id !== filterCompanyId) return false
      if (filterStatus && doc.processing_status !== filterStatus) return false
      if (
        q &&
        !doc.title.toLowerCase().includes(q) &&
        !doc.original_filename.toLowerCase().includes(q) &&
        !(doc.company_name || '').toLowerCase().includes(q)
      ) {
        return false
      }
      return true
    })
  }, [documents, filterCompanyId, filterStatus, searchQuery])

  const metrics = useMemo(() => {
    let indexed = 0
    let active = 0
    let failed = 0
    let totalChunks = 0
    for (const d of documents) {
      if (d.processing_status === 'indexed') indexed += 1
      else if (d.processing_status === 'failed') failed += 1
      else active += 1
      totalChunks += d.chunk_count || 0
    }
    return { total: documents.length, indexed, active, failed, totalChunks }
  }, [documents])

  const handleUpload = async (e) => {
    e.preventDefault()
    if (!uploadCompanyId || !uploadFile) return
    setUploading(true)
    setError(null)
    setNotice(null)
    try {
      const formData = new FormData()
      formData.append('company_id', uploadCompanyId)
      formData.append('title', uploadTitle.trim() || uploadFile.name.replace(/\.pdf$/i, ''))
      formData.append('background', backgroundMode ? 'true' : 'false')
      formData.append('file', uploadFile)

      const created = await apiRequest('/companies/admin/documents', {
        method: 'POST',
        body: formData,
      })
      setUploadTitle('')
      setUploadFile(null)
      if (uploadInputRef.current) uploadInputRef.current.value = ''
      setNotice(
        created.processing_status === 'indexed'
          ? `Uploaded and indexed "${created.title}" (${created.chunk_count} pgvector chunks).`
          : `Queued "${created.title}" for background indexing (${created.processing_status}).`,
      )
      await loadData({ silent: true })
    } catch (err) {
      setError(err.message)
    } finally {
      setUploading(false)
    }
  }

  const startEditing = (doc) => {
    setEditingId(doc.id)
    setEditForm({ title: doc.title, company_id: doc.company_id || '' })
  }

  const handleSaveEdit = async (docId) => {
    setBusyDocId(docId)
    setError(null)
    setNotice(null)
    try {
      await apiRequest(`/companies/admin/documents/${docId}`, {
        method: 'PATCH',
        body: JSON.stringify({
          title: editForm.title.trim(),
          company_id: editForm.company_id || null,
        }),
      })
      setEditingId(null)
      setNotice('Document metadata and company association updated.')
      await loadData({ silent: true })
    } catch (err) {
      setError(err.message)
    } finally {
      setBusyDocId(null)
    }
  }

  const handleReplaceFile = async (doc, file) => {
    if (!file) return
    setBusyDocId(doc.id)
    setError(null)
    setNotice(null)
    try {
      const formData = new FormData()
      formData.append('file', file)
      formData.append('background', backgroundMode ? 'true' : 'false')
      const updated = await apiRequest(`/companies/admin/documents/${doc.id}`, {
        method: 'PUT',
        body: formData,
      })
      setNotice(
        `Replaced "${updated.title}" with ${updated.original_filename} (${updated.processing_status}, ${updated.chunk_count} chunks).`,
      )
      await loadData({ silent: true })
    } catch (err) {
      setError(err.message)
    } finally {
      setBusyDocId(null)
    }
  }

  const handleReprocess = async (doc) => {
    setBusyDocId(doc.id)
    setError(null)
    setNotice(null)
    try {
      const updated = await apiRequest(
        `/companies/admin/documents/${doc.id}/reprocess?background=${backgroundMode ? 'true' : 'false'}`,
        { method: 'POST' },
      )
      setNotice(
        updated.processing_status === 'indexed'
          ? `Reprocessed "${updated.title}" (${updated.page_count}p, ${updated.chunk_count} pgvector chunks).`
          : `Reprocessing "${updated.title}": status is ${updated.processing_status}.`,
      )
      await loadData({ silent: true })
    } catch (err) {
      setError(err.message)
    } finally {
      setBusyDocId(null)
    }
  }

  const handleDelete = async (doc) => {
    if (!window.confirm(`Delete "${doc.title}" (${doc.original_filename}) and all its pgvector chunks?`)) {
      return
    }
    setBusyDocId(doc.id)
    setError(null)
    setNotice(null)
    try {
      await apiRequest(`/companies/admin/documents/${doc.id}`, { method: 'DELETE' })
      setNotice(`Deleted "${doc.title}" and cleaned up stored PDF & pgvector embeddings.`)
      await loadData({ silent: true })
    } catch (err) {
      setError(err.message)
    } finally {
      setBusyDocId(null)
    }
  }

  const handleViewPdf = async (doc) => {
    setError(null)
    try {
      await openAuthorizedPdf(`/companies/admin/documents/${doc.id}/download`)
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <div className="inline-flex items-center gap-2 rounded-full border border-accent/35 bg-accent/15 px-3 py-1 text-[11px] font-semibold text-accent-light">
            <ShieldCheck className="h-3.5 w-3.5" /> Administrator Console
          </div>
          <h1 className="mt-2 text-2xl font-bold tracking-tight text-ink">
            Company Knowledge Base PDF Manager
          </h1>
          <p className="mt-1 text-sm text-ink-muted">
            Upload, associate, replace, reprocess, and monitor placement PDFs indexed into pgvector for the Company Preparation Agent.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Link
            to="/companies"
            className="cm-btn-secondary inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-xs"
          >
            <Building2 className="h-4 w-4 text-accent-light" />
            Company Prep Hub
          </Link>
          <button
            type="button"
            onClick={() => loadData()}
            className="cm-btn-secondary inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-xs"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${hasActiveJobs ? 'animate-spin text-amber-400' : ''}`} />
            Refresh Status
          </button>
        </div>
      </div>

      {/* Metrics Summary */}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
        <div className="cm-card p-4">
          <p className="text-[11px] uppercase tracking-wider text-ink-muted">Total KB PDFs</p>
          <p className="mt-1 text-2xl font-bold text-ink">{metrics.total}</p>
        </div>
        <div className="cm-card p-4">
          <p className="text-[11px] uppercase tracking-wider text-ink-muted">Indexed</p>
          <p className="mt-1 text-2xl font-bold text-emerald-400">{metrics.indexed}</p>
        </div>
        <div className="cm-card p-4">
          <p className="text-[11px] uppercase tracking-wider text-ink-muted">Pending / Processing</p>
          <p className="mt-1 text-2xl font-bold text-amber-400">{metrics.active}</p>
        </div>
        <div className="cm-card p-4">
          <p className="text-[11px] uppercase tracking-wider text-ink-muted">Failed</p>
          <p className="mt-1 text-2xl font-bold text-rose-400">{metrics.failed}</p>
        </div>
        <div className="cm-card p-4">
          <p className="text-[11px] uppercase tracking-wider text-ink-muted">pgvector Chunks</p>
          <p className="mt-1 text-2xl font-bold text-accent-light">{metrics.totalChunks}</p>
        </div>
      </div>

      {error && <div className="cm-alert-error rounded-xl px-4 py-2.5 text-xs">{error}</div>}
      {notice && <div className="cm-alert-success rounded-xl px-4 py-2.5 text-xs">{notice}</div>}

      {/* Upload & Associate Panel */}
      <form onSubmit={handleUpload} className="cm-card space-y-4 border-accent/30 p-5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-ink">
            Upload & Associate Company Placement PDF
          </h2>
          <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-ink-secondary">
            <input
              type="checkbox"
              checked={backgroundMode}
              onChange={(e) => setBackgroundMode(e.target.checked)}
              className="rounded border-line-strong bg-input"
            />
            Process asynchronously in background (poll status)
          </label>
        </div>

        {companies.length === 0 ? (
          <p className="text-xs text-amber-300">
            No companies exist yet. Create a company in the{' '}
            <Link to="/companies" className="underline">
              Company Prep Hub
            </Link>{' '}
            first, then upload PDFs here.
          </p>
        ) : (
          <div className="grid gap-3 md:grid-cols-12">
            <div className="md:col-span-3">
              <label className="mb-1 block text-[11px] font-medium text-ink-muted">Company</label>
              <select
                required
                value={uploadCompanyId}
                onChange={(e) => setUploadCompanyId(e.target.value)}
                className="cm-input w-full rounded-xl px-3 py-2 text-xs"
              >
                {companies.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            </div>
            <div className="md:col-span-4">
              <label className="mb-1 block text-[11px] font-medium text-ink-muted">
                Document Title (optional)
              </label>
              <input
                type="text"
                placeholder="e.g. Campus Drive Brochure 2026-27"
                value={uploadTitle}
                onChange={(e) => setUploadTitle(e.target.value)}
                className="cm-input w-full rounded-xl px-3 py-2 text-xs"
              />
            </div>
            <div className="md:col-span-3">
              <label className="mb-1 block text-[11px] font-medium text-ink-muted">PDF File</label>
              <input
                ref={uploadInputRef}
                type="file"
                required
                accept=".pdf"
                onChange={(e) => setUploadFile(e.target.files?.[0] || null)}
                className="cm-input block w-full rounded-xl px-2.5 py-1.5 text-xs text-ink-secondary file:mr-2 file:rounded-lg file:border-0 file:bg-surface file:px-2.5 file:py-1 file:text-xs file:font-medium file:text-accent-light"
              />
            </div>
            <div className="flex items-end md:col-span-2">
              <button
                type="submit"
                disabled={uploading || !uploadFile || !uploadCompanyId}
                className="cm-btn-primary inline-flex w-full items-center justify-center gap-1.5 rounded-xl px-3.5 py-2 text-xs"
              >
                {uploading ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Upload className="h-4 w-4" />
                )}
                {uploading ? 'Indexing...' : 'Upload PDF'}
              </button>
            </div>
          </div>
        )}
      </form>

      {/* Filters & Search */}
      <div className="cm-card flex flex-wrap items-center justify-between gap-3 p-4">
        <div className="flex flex-wrap items-center gap-3">
          <div className="relative">
            <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-ink-subtle" />
            <input
              type="text"
              placeholder="Search title, filename, company..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              className="cm-input w-60 rounded-xl py-2 pl-8 pr-3 text-xs"
            />
          </div>
          <select
            value={filterCompanyId}
            onChange={(e) => setFilterCompanyId(e.target.value)}
            className="cm-input rounded-xl px-3 py-2 text-xs"
          >
            <option value="">All Companies</option>
            {companies.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
          <select
            value={filterStatus}
            onChange={(e) => setFilterStatus(e.target.value)}
            className="cm-input rounded-xl px-3 py-2 text-xs"
          >
            <option value="">All Statuses</option>
            <option value="indexed">Indexed</option>
            <option value="processing">Processing</option>
            <option value="pending">Queued</option>
            <option value="failed">Failed</option>
          </select>
        </div>
        <span className="text-xs text-ink-muted">
          Showing {filteredDocs.length} of {documents.length} document(s)
        </span>
      </div>

      {/* Document Management List */}
      <div className="space-y-3">
        {loading ? (
          <div className="cm-card flex items-center justify-center p-10 text-xs text-ink-muted">
            <Loader2 className="mr-2 h-4 w-4 animate-spin text-accent-light" /> Loading company documents...
          </div>
        ) : filteredDocs.length === 0 ? (
          <div className="cm-card p-10 text-center text-xs text-ink-muted">
            No company placement documents match the current filters. Upload a PDF above to index it into pgvector.
          </div>
        ) : (
          filteredDocs.map((doc) => {
            const isEditing = editingId === doc.id
            const isBusy = busyDocId === doc.id
            return (
              <div
                key={doc.id}
                className="cm-card p-4 transition hover:border-line-hover"
              >
                <div className="flex flex-wrap items-start justify-between gap-4">
                  <div className="min-w-0 flex-1 space-y-1.5">
                    {isEditing ? (
                      <div className="flex flex-wrap items-center gap-2">
                        <input
                          type="text"
                          value={editForm.title}
                          onChange={(e) => setEditForm({ ...editForm, title: e.target.value })}
                          className="cm-input min-w-[220px] flex-1 rounded-lg px-2.5 py-1.5 text-xs"
                        />
                        <select
                          value={editForm.company_id}
                          onChange={(e) => setEditForm({ ...editForm, company_id: e.target.value })}
                          className="cm-input rounded-lg px-2.5 py-1.5 text-xs"
                        >
                          {companies.map((c) => (
                            <option key={c.id} value={c.id}>
                              {c.name}
                            </option>
                          ))}
                        </select>
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => handleSaveEdit(doc.id)}
                          className="cm-btn-primary inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-xs"
                        >
                          <Check className="h-3.5 w-3.5" /> Save
                        </button>
                        <button
                          type="button"
                          onClick={() => setEditingId(null)}
                          className="cm-btn-secondary inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-xs"
                        >
                          <X className="h-3.5 w-3.5" /> Cancel
                        </button>
                      </div>
                    ) : (
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 className="truncate text-sm font-semibold text-ink">{doc.title}</h3>
                        <span className="rounded-md border border-line-strong bg-input px-2 py-0.5 text-[11px] font-medium text-ink-secondary">
                          {doc.company_name || 'Unassigned'}
                        </span>
                        <StatusBadge status={doc.processing_status} error={doc.processing_error} />
                        {doc.ocr_used && (
                          <span className="rounded-md border border-accent/30 bg-accent/15 px-2 py-0.5 text-[10px] font-medium text-accent-light">
                            OCR Used
                          </span>
                        )}
                      </div>
                    )}

                    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-ink-muted">
                      <span>File: {doc.original_filename}</span>
                      <span>Size: {formatBytes(doc.file_size_bytes)}</span>
                      <span>Pages: {doc.page_count}</span>
                      <span className="font-medium text-accent-light">
                        Chunks: {doc.chunk_count}
                      </span>
                      <span className="inline-flex items-center gap-1">
                        <Clock className="h-3 w-3" />
                        Updated {new Date(doc.updated_at || doc.created_at).toLocaleString()}
                      </span>
                    </div>

                    {doc.processing_error && (
                      <p className="cm-alert-error rounded-lg px-3 py-1.5 text-[11px]">
                        Error: {doc.processing_error}
                      </p>
                    )}
                  </div>

                  {/* Action Controls */}
                  <div className="flex flex-wrap items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => handleViewPdf(doc)}
                      title="Open stored PDF"
                      className="cm-btn-secondary inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-[11px]"
                    >
                      <ExternalLink className="h-3.5 w-3.5 text-accent-light" /> View
                    </button>

                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => startEditing(doc)}
                      title="Rename or associate with another company"
                      className="cm-btn-secondary inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-[11px]"
                    >
                      <Pencil className="h-3.5 w-3.5 text-ink-secondary" /> Edit
                    </button>

                    <label
                      title="Upload a replacement PDF and rebuild embeddings"
                      className={`cm-btn-secondary inline-flex cursor-pointer items-center gap-1 rounded-lg px-2.5 py-1.5 text-[11px] ${
                        isBusy ? 'pointer-events-none opacity-50' : ''
                      }`}
                    >
                      <FileUp className="h-3.5 w-3.5 text-amber-300" /> Replace
                      <input
                        type="file"
                        accept=".pdf"
                        className="hidden"
                        disabled={isBusy}
                        onChange={(e) => {
                          const f = e.target.files?.[0]
                          e.target.value = ''
                          if (f) handleReplaceFile(doc, f)
                        }}
                      />
                    </label>

                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => handleReprocess(doc)}
                      title="Re-run extraction, OCR fallback, and pgvector indexing"
                      className="cm-btn-secondary inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-[11px]"
                    >
                      <RotateCw
                        className={`h-3.5 w-3.5 text-emerald-400 ${isBusy ? 'animate-spin' : ''}`}
                      />
                      Reprocess
                    </button>

                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => handleDelete(doc)}
                      title="Delete document and embeddings"
                      className="cm-btn-danger inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-[11px]"
                    >
                      <Trash2 className="h-3.5 w-3.5" /> Delete
                    </button>
                  </div>
                </div>
              </div>
            )
          })
        )}
      </div>
    </div>
  )
}
