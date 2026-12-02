import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Building2, FileText, FileUp, Loader2, Plus, Send, ShieldCheck } from 'lucide-react'
import { apiRequest } from '../api/client'
import MarkdownMessage from '../components/MarkdownMessage'
import { useAuth } from '../context/AuthContext'

export default function CompaniesPage() {
  const { user } = useAuth()
  const [companies, setCompanies] = useState([])
  const [selected, setSelected] = useState(null)
  const [question, setQuestion] = useState('')
  const [answer, setAnswer] = useState(null)
  const [asking, setAsking] = useState(false)
  const [error, setError] = useState(null)

  // Admin state
  const [showAdmin, setShowAdmin] = useState(false)
  const [newCompany, setNewCompany] = useState({ name: '', industry: '', website: '', description: '' })
  const [newRole, setNewRole] = useState({
    job_role: '',
    package_lpa: '',
    min_cgpa: '',
    eligibility_criteria: '',
    allowed_branches: '',
    selection_rounds: '',
    application_deadline: '',
  })
  const [uploadingPdf, setUploadingPdf] = useState(false)

  const loadCompanies = useCallback(async (selectId) => {
    try {
      const list = await apiRequest('/companies')
      setCompanies(list)
      if (list.length > 0) {
        const match = selectId ? list.find((c) => c.id === selectId) : list[0]
        setSelected(match || list[0])
      } else {
        setSelected(null)
      }
    } catch (err) {
      setError(err.message)
    }
  }, [])

  useEffect(() => {
    loadCompanies()
  }, [loadCompanies])

  const handleAsk = async (e) => {
    e.preventDefault()
    if (!selected || !question.trim()) return
    setAsking(true)
    setError(null)
    try {
      const res = await apiRequest(`/companies/${selected.id}/ask`, {
        method: 'POST',
        body: JSON.stringify({ question }),
      })
      setAnswer(res)
    } catch (err) {
      setError(err.message)
    } finally {
      setAsking(false)
    }
  }

  const handleCreateCompany = async (e) => {
    e.preventDefault()
    setError(null)
    try {
      const created = await apiRequest('/companies', {
        method: 'POST',
        body: JSON.stringify(newCompany),
      })
      setNewCompany({ name: '', industry: '', website: '', description: '' })
      await loadCompanies(created.id)
    } catch (err) {
      setError(err.message)
    }
  }

  const handleAddRole = async (e) => {
    e.preventDefault()
    if (!selected) return
    setError(null)
    try {
      await apiRequest(`/companies/${selected.id}/recruitment-info`, {
        method: 'POST',
        body: JSON.stringify({
          job_role: newRole.job_role,
          package_lpa: newRole.package_lpa || null,
          min_cgpa: newRole.min_cgpa ? Number(newRole.min_cgpa) : null,
          eligibility_criteria: newRole.eligibility_criteria || null,
          allowed_branches: newRole.allowed_branches
            .split(',')
            .map((s) => s.trim())
            .filter(Boolean),
          selection_rounds: newRole.selection_rounds
            .split(',')
            .map((s) => s.trim())
            .filter(Boolean),
          application_deadline: newRole.application_deadline || null,
        }),
      })
      setNewRole({
        job_role: '',
        package_lpa: '',
        min_cgpa: '',
        eligibility_criteria: '',
        allowed_branches: '',
        selection_rounds: '',
        application_deadline: '',
      })
      await loadCompanies(selected.id)
    } catch (err) {
      setError(err.message)
    }
  }

  const handleUploadBrochure = async (file) => {
    if (!selected || !file) return
    setUploadingPdf(true)
    setError(null)
    try {
      const formData = new FormData()
      formData.append('title', file.name.replace(/\.pdf$/i, ''))
      formData.append('file', file)
      await apiRequest(`/companies/${selected.id}/documents`, {
        method: 'POST',
        body: formData,
      })
      await loadCompanies(selected.id)
    } catch (err) {
      setError(err.message)
    } finally {
      setUploadingPdf(false)
    }
  }

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-ink">Company Preparation Hub</h1>
          <p className="mt-1 text-sm text-ink-muted">
            Structured recruitment records + pgvector RAG over uploaded company placement documents.
          </p>
        </div>
        {user?.role === 'admin' && (
          <div className="flex flex-wrap items-center gap-2">
            <Link
              to="/admin/documents"
              className="inline-flex items-center gap-2 rounded-xl border border-accent/35 bg-accent/15 px-3.5 py-2 text-xs font-semibold text-accent-light transition hover:bg-accent/25"
            >
              <FileText className="h-4 w-4" />
              Manage KB PDFs
            </Link>
            <button
              type="button"
              onClick={() => setShowAdmin((v) => !v)}
              className="cm-btn-secondary inline-flex items-center gap-2 rounded-xl px-3.5 py-2 text-xs"
            >
              <ShieldCheck className="h-4 w-4 text-accent-light" />
              {showAdmin ? 'Hide Admin KB Controls' : 'Admin Knowledge Base'}
            </button>
          </div>
        )}
      </div>

      {error && <div className="cm-alert-error rounded-xl px-4 py-2.5 text-xs">{error}</div>}

      {showAdmin && user?.role === 'admin' && (
        <div className="cm-card grid gap-4 border-accent/30 p-5 md:grid-cols-2">
          <form onSubmit={handleCreateCompany} className="space-y-3">
            <h2 className="text-sm font-semibold text-ink">Add Company</h2>
            <input
              type="text"
              required
              placeholder="Company Name (e.g. Google)"
              value={newCompany.name}
              onChange={(e) => setNewCompany({ ...newCompany, name: e.target.value })}
              className="cm-input w-full rounded-xl px-3 py-2 text-xs"
            />
            <div className="grid grid-cols-2 gap-2">
              <input
                type="text"
                placeholder="Industry"
                value={newCompany.industry}
                onChange={(e) => setNewCompany({ ...newCompany, industry: e.target.value })}
                className="cm-input rounded-xl px-3 py-2 text-xs"
              />
              <input
                type="text"
                placeholder="Website URL"
                value={newCompany.website}
                onChange={(e) => setNewCompany({ ...newCompany, website: e.target.value })}
                className="cm-input rounded-xl px-3 py-2 text-xs"
              />
            </div>
            <textarea
              rows={2}
              placeholder="Company Overview"
              value={newCompany.description}
              onChange={(e) => setNewCompany({ ...newCompany, description: e.target.value })}
              className="cm-input w-full rounded-xl px-3 py-2 text-xs"
            />
            <button
              type="submit"
              className="cm-btn-primary inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-xs"
            >
              <Plus className="h-3.5 w-3.5" /> Create Company
            </button>
          </form>

          {selected && (
            <form onSubmit={handleAddRole} className="space-y-2.5">
              <h2 className="text-sm font-semibold text-ink">Add Role for {selected.name}</h2>
              <div className="grid grid-cols-3 gap-2">
                <input
                  type="text"
                  required
                  placeholder="Job Role"
                  value={newRole.job_role}
                  onChange={(e) => setNewRole({ ...newRole, job_role: e.target.value })}
                  className="cm-input col-span-2 rounded-xl px-3 py-2 text-xs"
                />
                <input
                  type="text"
                  placeholder="Package (e.g. 12 LPA)"
                  value={newRole.package_lpa}
                  onChange={(e) => setNewRole({ ...newRole, package_lpa: e.target.value })}
                  className="cm-input rounded-xl px-3 py-2 text-xs"
                />
              </div>
              <div className="grid grid-cols-2 gap-2">
                <input
                  type="number"
                  step="0.1"
                  placeholder="Min CGPA (e.g. 7.0)"
                  value={newRole.min_cgpa}
                  onChange={(e) => setNewRole({ ...newRole, min_cgpa: e.target.value })}
                  className="cm-input rounded-xl px-3 py-2 text-xs"
                />
                <input
                  type="text"
                  placeholder="Deadline (e.g. 2026-10-30)"
                  value={newRole.application_deadline}
                  onChange={(e) =>
                    setNewRole({ ...newRole, application_deadline: e.target.value })
                  }
                  className="cm-input rounded-xl px-3 py-2 text-xs"
                />
              </div>
              <input
                type="text"
                placeholder="Allowed Branches (comma-separated: CSE, IT, ECE)"
                value={newRole.allowed_branches}
                onChange={(e) => setNewRole({ ...newRole, allowed_branches: e.target.value })}
                className="cm-input w-full rounded-xl px-3 py-2 text-xs"
              />
              <input
                type="text"
                placeholder="Selection Rounds (comma-separated: OA, Tech 1, HR)"
                value={newRole.selection_rounds}
                onChange={(e) => setNewRole({ ...newRole, selection_rounds: e.target.value })}
                className="cm-input w-full rounded-xl px-3 py-2 text-xs"
              />
              <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                <button
                  type="submit"
                  className="cm-btn-primary inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-xs"
                >
                  <Plus className="h-3.5 w-3.5" /> Save Role
                </button>
                <label className="cm-btn-secondary inline-flex cursor-pointer items-center gap-1.5 rounded-xl px-3 py-2 text-xs">
                  <FileUp className="h-3.5 w-3.5 text-accent-light" />
                  {uploadingPdf ? 'Indexing PDF...' : 'Upload Brochure PDF'}
                  <input
                    type="file"
                    accept=".pdf"
                    className="hidden"
                    disabled={uploadingPdf}
                    onChange={(e) => handleUploadBrochure(e.target.files?.[0])}
                  />
                </label>
              </div>
            </form>
          )}
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-12">
        {/* Company list */}
        <div className="space-y-2 lg:col-span-4">
          {companies.length === 0 ? (
            <div className="cm-card p-6 text-center text-xs text-ink-muted">
              No companies added yet. Run the seed script or add a company as an admin.
            </div>
          ) : (
            companies.map((comp) => (
              <button
                key={comp.id}
                type="button"
                onClick={() => {
                  setSelected(comp)
                  setAnswer(null)
                }}
                className={`flex w-full items-start gap-3 rounded-xl border p-4 text-left transition ${
                  selected?.id === comp.id
                    ? 'border-accent/60 bg-surface'
                    : 'border-line bg-surface/55 hover:border-line-hover hover:bg-surface'
                }`}
              >
                <Building2
                  className={`mt-0.5 h-5 w-5 shrink-0 ${
                    selected?.id === comp.id ? 'text-accent-light' : 'text-ink-muted'
                  }`}
                />
                <div className="min-w-0">
                  <p className="font-semibold text-ink">{comp.name}</p>
                  <p className="truncate text-xs text-ink-muted">
                    {comp.industry || 'Placement Partner'}
                  </p>
                  <p className="mt-1 text-[11px] text-ink-subtle">
                    {comp.recruitment_info?.length || 0} role(s) • {comp.documents?.length || 0} PDF(s)
                  </p>
                </div>
              </button>
            ))
          )}
        </div>

        {/* Selected Company Detail + RAG Ask */}
        {selected && (
          <div className="space-y-5 lg:col-span-8">
            <div className="cm-card p-6">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                  <h2 className="text-xl font-bold text-ink">{selected.name}</h2>
                  <p className="text-xs text-ink-muted">{selected.industry}</p>
                </div>
                {selected.website && (
                  <a
                    href={selected.website}
                    target="_blank"
                    rel="noreferrer"
                    className="text-xs font-medium text-accent-light hover:underline"
                  >
                    {selected.website}
                  </a>
                )}
              </div>
              {selected.description && (
                <p className="mt-3 text-sm text-ink-secondary">{selected.description}</p>
              )}

              <h3 className="mt-5 text-xs font-semibold uppercase tracking-wider text-ink-muted">
                Structured Recruitment Details
              </h3>
              <div className="mt-2 space-y-3">
                {selected.recruitment_info?.length ? (
                  selected.recruitment_info.map((info) => (
                    <div key={info.id} className="cm-panel p-4 text-xs">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-sm font-semibold text-ink">{info.job_role}</span>
                        <span className="rounded-md border border-accent/30 bg-accent/15 px-2 py-0.5 font-semibold text-accent-light">
                          {info.package_lpa || 'Package N/A'}
                        </span>
                      </div>
                      <div className="mt-2 grid gap-1.5 text-ink-secondary sm:grid-cols-2">
                        <p>
                          <strong className="text-ink-muted">Min CGPA:</strong>{' '}
                          {info.min_cgpa ?? 'N/A'}
                        </p>
                        <p>
                          <strong className="text-ink-muted">Branches:</strong>{' '}
                          {info.allowed_branches?.join(', ') || 'N/A'}
                        </p>
                        <p>
                          <strong className="text-ink-muted">Rounds:</strong>{' '}
                          {info.selection_rounds?.join(' → ') || 'N/A'}
                        </p>
                        <p>
                          <strong className="text-ink-muted">Deadline:</strong>{' '}
                          {info.application_deadline || 'N/A'}
                        </p>
                      </div>
                      {info.eligibility_criteria && (
                        <p className="mt-2 text-ink-muted">{info.eligibility_criteria}</p>
                      )}
                    </div>
                  ))
                ) : (
                  <p className="text-xs text-ink-subtle">No structured role records yet.</p>
                )}
              </div>

              {selected.documents?.length > 0 && (
                <div className="mt-5">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
                    Indexed Knowledge Base PDFs
                  </h3>
                  <div className="mt-2 flex flex-wrap gap-2">
                    {selected.documents.map((doc) => (
                      <span
                        key={doc.id}
                        className="rounded-lg border border-line-strong bg-input px-3 py-1.5 text-xs text-ink-secondary"
                      >
                        {doc.title} ({doc.page_count}p, {doc.chunk_count ?? 0} chunks
                        {doc.ocr_used ? ', OCR' : ''} • {doc.processing_status || 'indexed'})
                      </span>
                    ))}
                  </div>
                </div>
              )}
            </div>

            <div className="cm-card p-6">
              <h3 className="text-sm font-semibold text-ink">
                Ask Company Preparation Agent ({selected.name})
              </h3>
              <form onSubmit={handleAsk} className="mt-3 flex gap-2">
                <input
                  type="text"
                  value={question}
                  onChange={(e) => setQuestion(e.target.value)}
                  placeholder={`Ask about ${selected.name} rounds, prep strategy, coding topics, or eligibility...`}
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

              {answer && (
                <div className="cm-panel mt-4 p-4">
                  <div className="mb-2 flex items-center gap-2 text-[11px] text-ink-muted">
                    <span className="rounded bg-input px-2 py-0.5 text-accent-light">
                      {answer.source}
                    </span>
                    <span>
                      {answer.used_llm ? 'Groq AI + RAG' : 'Deterministic DB (0 LLM)'}
                    </span>
                  </div>
                  <MarkdownMessage content={answer.answer} />
                  {answer.citations?.length > 0 && (
                    <div className="mt-3 border-t border-line pt-2 text-[11px] text-ink-muted">
                      Sources:{' '}
                      {answer.citations
                        .map((c, i) => `[${i + 1}] ${c.title} (p.${c.page_number || '?'})`)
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
