import { useCallback, useEffect, useState } from 'react'
import { CheckCircle2, FileSearch, FileUp, Loader2, Sparkles, Trash2 } from 'lucide-react'
import { apiRequest } from '../api/client'

export default function ResumePage() {
  const [resumes, setResumes] = useState([])
  const [selected, setSelected] = useState(null)
  const [uploading, setUploading] = useState(false)
  const [analyzing, setAnalyzing] = useState(false)
  const [error, setError] = useState(null)

  const loadResumes = useCallback(async (preferId) => {
    try {
      const list = await apiRequest('/resumes')
      setResumes(list)
      if (list.length > 0) {
        const match = preferId
          ? list.find((r) => r.id === preferId)
          : list.find((r) => r.is_active) || list[0]
        setSelected(match || list[0])
      } else {
        setSelected(null)
      }
    } catch (err) {
      setError(err.message)
    }
  }, [])

  useEffect(() => {
    loadResumes()
  }, [loadResumes])

  const handleUpload = async (file) => {
    if (!file) return
    setUploading(true)
    setError(null)
    try {
      const formData = new FormData()
      formData.append('file', file)
      const created = await apiRequest('/resumes/upload', { method: 'POST', body: formData })
      await loadResumes(created.id)
    } catch (err) {
      setError(err.message)
    } finally {
      setUploading(false)
    }
  }

  const handleAnalyze = async (forceRefresh = false) => {
    if (!selected) return
    setAnalyzing(true)
    setError(null)
    try {
      const res = await apiRequest(
        `/resumes/${selected.id}/analyze?force_refresh=${forceRefresh}`,
        { method: 'POST' },
      )
      setSelected(res.resume)
      setResumes((prev) => prev.map((r) => (r.id === res.resume.id ? res.resume : r)))
    } catch (err) {
      setError(err.message)
    } finally {
      setAnalyzing(false)
    }
  }

  const handleDelete = async (id) => {
    try {
      await apiRequest(`/resumes/${id}`, { method: 'DELETE' })
      await loadResumes()
    } catch (err) {
      setError(err.message)
    }
  }

  const parsed = selected?.parsed_sections || {}
  const analysis = selected?.analysis_json

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-ink">
            Resume & Preparation Analyzer
          </h1>
          <p className="mt-1 text-sm text-ink-muted">
            Deterministic section & skill extraction + Groq AI assessment & tailored interview questions.
          </p>
        </div>

        <label className="cm-btn-primary inline-flex cursor-pointer items-center gap-2 rounded-xl px-4 py-2.5 text-xs">
          {uploading ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : (
            <FileUp className="h-4 w-4" />
          )}
          {uploading ? 'Extracting Resume...' : 'Upload PDF Resume'}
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
        {/* Saved resumes list */}
        <div className="space-y-2 lg:col-span-4">
          {resumes.length === 0 ? (
            <div className="cm-card p-6 text-center text-xs text-ink-muted">
              Upload your PDF resume once to reference it across chat, resume prep, and resume-based mock interviews.
            </div>
          ) : (
            resumes.map((r) => (
              <div
                key={r.id}
                onClick={() => setSelected(r)}
                className={`flex cursor-pointer items-center justify-between rounded-xl border p-3.5 transition ${
                  selected?.id === r.id
                    ? 'border-accent/60 bg-surface'
                    : 'border-line bg-surface/55 hover:border-line-hover hover:bg-surface'
                }`}
              >
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <FileSearch className="h-4 w-4 shrink-0 text-accent-light" />
                    <p className="truncate text-sm font-semibold text-ink">{r.original_filename}</p>
                  </div>
                  <p className="mt-1 text-[11px] text-ink-muted">
                    {r.extracted_skills?.length || 0} skills detected
                    {r.is_active && (
                      <span className="ml-2 rounded border border-accent/30 bg-accent/15 px-1.5 py-0.5 text-[10px] font-medium text-accent-light">
                        Active
                      </span>
                    )}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation()
                    handleDelete(r.id)
                  }}
                  className="rounded-lg p-1.5 text-ink-subtle transition hover:bg-input hover:text-rose-400"
                >
                  <Trash2 className="h-4 w-4" />
                </button>
              </div>
            ))
          )}
        </div>

        {/* Resume details + Analysis */}
        {selected && (
          <div className="space-y-5 lg:col-span-8">
            <div className="cm-card p-6">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <h2 className="text-lg font-bold text-ink">{selected.original_filename}</h2>
                  <p className="text-xs text-ink-muted">
                    Word count: {parsed.word_count || 0} • Missing standard sections:{' '}
                    {parsed.missing_sections?.length ? parsed.missing_sections.join(', ') : 'None'}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => handleAnalyze(Boolean(analysis))}
                  disabled={analyzing}
                  className="cm-btn-primary inline-flex items-center gap-2 rounded-xl px-4 py-2 text-xs"
                >
                  {analyzing ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Sparkles className="h-4 w-4" />
                  )}
                  {analysis ? 'Re-Analyze Resume (AI)' : 'Analyze Resume (AI)'}
                </button>
              </div>

              <div className="mt-4">
                <h3 className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
                  Deterministically Extracted Technical Skills
                </h3>
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {selected.extracted_skills?.length ? (
                    selected.extracted_skills.map((skill) => (
                      <span
                        key={skill}
                        className="rounded-md border border-line-strong bg-input px-2.5 py-1 text-xs text-accent-light"
                      >
                        {skill}
                      </span>
                    ))
                  ) : (
                    <span className="text-xs text-ink-subtle">
                      No standard skill keywords matched.
                    </span>
                  )}
                </div>
              </div>

              {parsed.sections && Object.keys(parsed.sections).length > 0 && (
                <div className="mt-4">
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
                    Detected Sections
                  </h3>
                  <div className="mt-2 flex flex-wrap gap-2">
                    {Object.keys(parsed.sections).map((sec) => (
                      <span
                        key={sec}
                        className="inline-flex items-center gap-1 rounded-md border border-accent/30 bg-accent/15 px-2 py-0.5 text-xs capitalize text-accent-light"
                      >
                        <CheckCircle2 className="h-3 w-3" /> {sec}
                      </span>
                    ))}
                  </div>
                </div>
              )}
            </div>

            {analysis && (
              <div className="cm-card space-y-4 p-6 text-sm">
                <div className="flex items-center justify-between">
                  <h3 className="text-base font-bold text-ink">AI Resume Assessment</h3>
                  <span className="rounded-lg border border-accent/35 bg-accent/15 px-3 py-1 text-sm font-bold text-accent-light">
                    {analysis.score_out_of_10 ?? '-'}/10
                  </span>
                </div>
                <p className="text-xs leading-relaxed text-ink-secondary">
                  {analysis.overall_assessment}
                </p>

                <div className="grid gap-4 md:grid-cols-2">
                  <div className="cm-panel p-4">
                    <h4 className="text-xs font-semibold uppercase text-emerald-400">Strengths</h4>
                    <ul className="mt-2 list-disc space-y-1 pl-4 text-xs text-ink-secondary">
                      {(analysis.strengths || []).map((s, i) => (
                        <li key={i}>{s}</li>
                      ))}
                    </ul>
                  </div>
                  <div className="cm-panel p-4">
                    <h4 className="text-xs font-semibold uppercase text-amber-400">
                      Weaknesses & Gaps
                    </h4>
                    <ul className="mt-2 list-disc space-y-1 pl-4 text-xs text-ink-secondary">
                      {[...(analysis.weaknesses || []), ...(analysis.missing_information || [])].map(
                        (w, i) => (
                          <li key={i}>{w}</li>
                        ),
                      )}
                    </ul>
                  </div>
                </div>

                {analysis.project_analysis?.length > 0 && (
                  <div className="cm-panel p-4">
                    <h4 className="text-xs font-semibold uppercase text-accent-light">
                      Project Analysis
                    </h4>
                    <div className="mt-2 space-y-2.5 text-xs">
                      {analysis.project_analysis.map((p, i) => (
                        <div
                          key={i}
                          className="border-t border-line pt-2 first:border-t-0 first:pt-0"
                        >
                          <p className="font-semibold text-ink">{p.project_name}</p>
                          <p className="text-ink-secondary">{p.assessment}</p>
                          {p.suggested_improvements && (
                            <p className="mt-0.5 text-accent-light">
                              Tip: {p.suggested_improvements}
                            </p>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                <div className="grid gap-4 md:grid-cols-2">
                  <div className="cm-panel p-4">
                    <h4 className="text-xs font-semibold uppercase text-ink">
                      Improvement Recommendations
                    </h4>
                    <ul className="mt-2 list-disc space-y-1 pl-4 text-xs text-ink-secondary">
                      {(analysis.improvement_recommendations || []).map((r, i) => (
                        <li key={i}>{r}</li>
                      ))}
                    </ul>
                  </div>
                  <div className="cm-panel p-4">
                    <h4 className="text-xs font-semibold uppercase text-accent-light">
                      Placement Prep Suggestions
                    </h4>
                    <ul className="mt-2 list-disc space-y-1 pl-4 text-xs text-ink-secondary">
                      {(analysis.placement_prep_suggestions || []).map((p, i) => (
                        <li key={i}>{p}</li>
                      ))}
                    </ul>
                  </div>
                </div>

                {analysis.interview_questions?.length > 0 && (
                  <div className="cm-panel p-4">
                    <h4 className="text-xs font-semibold uppercase text-rose-300">
                      Potential Resume-Based Interview Questions
                    </h4>
                    <div className="mt-2 space-y-2 text-xs">
                      {analysis.interview_questions.map((q, i) => (
                        <div key={i} className="rounded-lg border border-line bg-input p-2.5">
                          <span className="mr-2 rounded bg-surface px-1.5 py-0.5 text-[10px] font-semibold text-accent-light">
                            {q.category || 'Technical'}
                          </span>
                          <span className="text-ink-secondary">{q.question}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
