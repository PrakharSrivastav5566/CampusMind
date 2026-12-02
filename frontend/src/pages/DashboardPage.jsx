import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  AlertTriangle,
  ArrowRight,
  Building2,
  CheckCircle2,
  FileSearch,
  FileText,
  MessageSquare,
  Mic,
} from 'lucide-react'
import { apiRequest } from '../api/client'
import { useAuth } from '../context/AuthContext'

export default function DashboardPage() {
  const { user } = useAuth()
  const [stats, setStats] = useState(null)

  useEffect(() => {
    let active = true
    Promise.all([
      apiRequest('/health'),
      apiRequest('/companies'),
      apiRequest('/resumes'),
      apiRequest('/documents'),
      apiRequest('/interviews'),
    ])
      .then(([health, companies, resumes, documents, interviews]) => {
        if (!active) return
        setStats({ health, companies, resumes, documents, interviews })
      })
      .catch(() => {})
    return () => {
      active = false
    }
  }, [])

  const cards = [
    {
      title: 'Unified Placement Chat',
      desc: 'Central LangGraph Coordinator routing automatically across all four specialists with minimal LLM usage.',
      to: '/chat',
      icon: MessageSquare,
      iconTone: 'text-accent-light',
      cta: 'Open Chat',
    },
    {
      title: 'Company Preparation',
      desc: `${stats?.companies?.length ?? 0} companies indexed with structured eligibility, packages & pgvector brochure RAG.`,
      to: '/companies',
      icon: Building2,
      iconTone: 'text-ink-secondary',
      cta: 'Explore Companies',
    },
    {
      title: 'Resume Analyzer',
      desc: `${stats?.resumes?.length ?? 0} resume(s) uploaded. Extract skills, detect gaps & generate project interview questions.`,
      to: '/resume',
      icon: FileSearch,
      iconTone: 'text-accent-light',
      cta: 'Analyze Resume',
    },
    {
      title: 'Document Workspace',
      desc: `${stats?.documents?.length ?? 0} placement PDF(s) indexed with PyMuPDF + Tesseract OCR and ReportLab summary export.`,
      to: '/documents',
      icon: FileText,
      iconTone: 'text-amber-300',
      cta: 'Manage PDFs',
    },
    {
      title: 'Voice Mock Interview',
      desc: `${stats?.interviews?.length ?? 0} interview session(s). Practice with faster-whisper STT, SpeechSynthesis & scored reports.`,
      to: '/interviews',
      icon: Mic,
      iconTone: 'text-rose-300',
      cta: 'Start Interview',
    },
  ]

  const llmReady = stats?.health?.llm_configured

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-6">
      <div className="cm-card flex flex-wrap items-center justify-between gap-4 p-6">
        <div>
          <p className="text-xs font-semibold uppercase tracking-wider text-accent-light">
            Welcome back, {user?.full_name}
          </p>
          <h1 className="mt-1 text-2xl font-bold tracking-tight text-ink">
            CampusMind Placement Hub
          </h1>
          <p className="mt-1 text-sm text-ink-muted">
            Start in the unified chatbot or jump directly into a specialized placement workflow.
          </p>
        </div>
        <Link
          to="/chat"
          className="cm-btn-primary inline-flex items-center gap-2 rounded-xl px-4 py-2.5 text-sm"
        >
          Launch Placement Chat
          <ArrowRight className="h-4 w-4" />
        </Link>
      </div>

      {stats && (
        <div
          className={`flex items-center gap-3 rounded-xl px-4 py-3 text-xs ${
            llmReady ? 'cm-alert-success' : 'cm-alert-warning'
          }`}
        >
          {llmReady ? (
            <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
          ) : (
            <AlertTriangle className="h-4 w-4 shrink-0 text-amber-400" />
          )}
          <span>
            {llmReady
              ? 'PostgreSQL + pgvector, local embeddings, faster-whisper STT, and Groq LLM are active.'
              : 'PostgreSQL + pgvector, local embeddings, OCR, and faster-whisper are active. Configure GROQ_API_KEY in .env to enable live Groq AI reasoning.'}
          </span>
        </div>
      )}

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {cards.map(({ title, desc, to, icon: Icon, iconTone, cta }) => (
          <Link
            key={to}
            to={to}
            className="cm-card group flex flex-col justify-between p-5 transition hover:border-accent/45 hover:bg-surface-hover"
          >
            <div>
              <div className="inline-flex rounded-xl border border-line-strong bg-input p-2.5">
                <Icon className={`h-5 w-5 ${iconTone}`} />
              </div>
              <h2 className="mt-4 text-base font-semibold text-ink">{title}</h2>
              <p className="mt-1.5 text-xs leading-relaxed text-ink-muted">{desc}</p>
            </div>
            <div className="mt-4 flex items-center gap-1.5 text-xs font-semibold text-accent-light group-hover:text-ink">
              <span>{cta}</span>
              <ArrowRight className="h-3.5 w-3.5 transition group-hover:translate-x-0.5" />
            </div>
          </Link>
        ))}
      </div>
    </div>
  )
}
