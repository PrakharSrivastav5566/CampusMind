import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useLocation } from 'react-router-dom'
import {
  CheckCircle2,
  Download,
  Loader2,
  Mic,
  MicOff,
  Play,
  Send,
  Square,
  Volume2,
} from 'lucide-react'
import { apiRequest, buildInterviewWsUrl, downloadPdf } from '../api/client'

export default function InterviewPage() {
  const location = useLocation()
  const navSessionId = location.state?.session_id || ''
  const navCompanyName = location.state?.company_name || ''

  const [sessions, setSessions] = useState([])
  const [activeSession, setActiveSession] = useState(null)
  const [resumes, setResumes] = useState([])
  const [companies, setCompanies] = useState([])

  // Setup config
  const [category, setCategory] = useState('technical')
  const [topic, setTopic] = useState('Data Structures, Algorithms & System Design')
  const [companyName, setCompanyName] = useState('')
  const [resumeId, setResumeId] = useState('')
  const [totalQuestions, setTotalQuestions] = useState(3)
  const [starting, setStarting] = useState(false)

  // Voice & recording state
  const [micPermission, setMicPermission] = useState('unknown')
  const [recording, setRecording] = useState(false)
  const [processingStage, setProcessingStage] = useState('')
  const [autoSpeak, setAutoSpeak] = useState(true)
  const [textAnswer, setTextAnswer] = useState('')
  const [error, setError] = useState(null)

  const mediaRecorderRef = useRef(null)
  const chunksRef = useRef([])
  const wsRef = useRef(null)

  const loadInitial = useCallback(async () => {
    try {
      const [sessList, resList, compList] = await Promise.all([
        apiRequest('/interviews'),
        apiRequest('/resumes'),
        apiRequest('/companies'),
      ])
      setSessions(sessList)
      setResumes(resList)
      setCompanies(
        compList.filter(
          (c) =>
            (c.recruitment_info?.length || 0) > 0 ||
            (c.documents || []).some(
              (d) => d.processing_status === 'indexed' && (d.chunk_count ?? 0) > 0,
            ),
        ),
      )
      if (sessList.length > 0) {
        const requested = navSessionId ? sessList.find((s) => s.id === navSessionId) : null
        setActiveSession(requested || sessList[0])
      }
      if (navCompanyName) {
        setCompanyName(navCompanyName)
      }
      const activeRes = resList.find((r) => r.is_active) || resList[0]
      if (activeRes) setResumeId(activeRes.id)
    } catch (err) {
      setError(err.message)
    }
  }, [navCompanyName, navSessionId])

  useEffect(() => {
    loadInitial()
    return () => {
      wsRef.current?.close()
      window.speechSynthesis?.cancel()
    }
  }, [loadInitial])

  const speakText = useCallback((text) => {
    if (!('speechSynthesis' in window) || !text) return
    window.speechSynthesis.cancel()
    const utter = new SpeechSynthesisUtterance(text)
    utter.rate = 1.0
    window.speechSynthesis.speak(utter)
  }, [])

  const currentQuestion = activeSession?.questions?.find((q) => !q.response) || null

  const refreshActiveSession = async (sessionId) => {
    const updated = await apiRequest(`/interviews/${sessionId}`)
    setActiveSession(updated)
    setSessions((prev) => [updated, ...prev.filter((s) => s.id !== updated.id)])
    return updated
  }

  const startSessionRequest = async (targetCompanyName) => {
    setStarting(true)
    setError(null)
    try {
      const created = await apiRequest('/interviews', {
        method: 'POST',
        body: JSON.stringify({
          category,
          topic: topic || null,
          company_name: targetCompanyName || null,
          resume_id: resumeId || null,
          total_questions: Number(totalQuestions),
        }),
      })
      setActiveSession(created)
      setSessions((prev) => [created, ...prev])
      if (autoSpeak && created.questions?.[0]) {
        speakText(created.questions[0].question_text)
      }
    } catch (err) {
      setError(err.message)
    } finally {
      setStarting(false)
    }
  }

  const handleCategoryChange = (nextCategory) => {
    setCategory(nextCategory)
    setError(null)
    if (nextCategory === 'resume' && !resumeId && resumes.length > 0) {
      const preferred = resumes.find((r) => r.is_active) || resumes[0]
      setResumeId(preferred.id)
    }
  }

  const handleStartSession = async (e) => {
    e.preventDefault()
    if (category === 'resume' && !resumeId) {
      setError(
        'Please upload a PDF resume in Resume Analyzer (or switch to Technical / HR mode) before launching a Resume-Based interview.',
      )
      return
    }
    await startSessionRequest(companyName.trim())
  }

  const audioFilenameForType = (mimeType = '') => {
    const lower = mimeType.toLowerCase()
    if (lower.includes('mp4') || lower.includes('m4a')) return 'answer.mp4'
    if (lower.includes('ogg')) return 'answer.ogg'
    if (lower.includes('wav')) return 'answer.wav'
    return 'answer.webm'
  }

  const submitAudioHttpFallback = async (blob, questionId) => {
    setProcessingStage('Transcribing audio with faster-whisper & evaluating...')
    const formData = new FormData()
    formData.append('question_id', questionId)
    formData.append('audio', blob, audioFilenameForType(blob.type))
    const result = await apiRequest(`/interviews/${activeSession.id}/answer-audio`, {
      method: 'POST',
      body: formData,
    })
    await refreshActiveSession(activeSession.id)
    if (autoSpeak && result.next_question) {
      speakText(result.next_question.question_text)
    }
  }

  const sendRecordedBlob = async (blob, questionId) => {
    setError(null)
    try {
      const result = await new Promise((resolve, reject) => {
        const ws = new WebSocket(buildInterviewWsUrl(activeSession.id))
        wsRef.current = ws
        let settled = false

        ws.onopen = async () => {
          setProcessingStage('Uploading audio via WebSocket...')
          ws.send(JSON.stringify({ type: 'select_question', question_id: questionId }))
          const buf = await blob.arrayBuffer()
          ws.send(buf)
        }

        ws.onmessage = (event) => {
          const msg = JSON.parse(event.data)
          if (msg.type === 'status') {
            setProcessingStage(
              msg.stage === 'transcribing'
                ? 'Transcribing spoken answer locally (faster-whisper)...'
                : 'Evaluating answer with Groq AI...',
            )
          } else if (msg.type === 'result') {
            settled = true
            ws.close()
            resolve(msg.data)
          } else if (msg.type === 'error') {
            settled = true
            ws.close()
            reject(new Error(msg.detail || 'WebSocket processing error'))
          }
        }

        ws.onerror = () => {
          if (!settled) {
            settled = true
            reject(new Error('WS_FALLBACK'))
          }
        }

        ws.onclose = () => {
          if (!settled) {
            settled = true
            reject(new Error('WS_FALLBACK'))
          }
        }
      })

      await refreshActiveSession(activeSession.id)
      if (autoSpeak && result.next_question) {
        speakText(result.next_question.question_text)
      }
    } catch (err) {
      if (err instanceof Error && err.message === 'WS_FALLBACK') {
        try {
          await submitAudioHttpFallback(blob, questionId)
        } catch (fallbackErr) {
          setError(fallbackErr instanceof Error ? fallbackErr.message : 'Audio submission failed')
        }
      } else {
        setError(err instanceof Error ? err.message : 'Audio processing failed')
      }
    } finally {
      setProcessingStage('')
    }
  }

  const startRecording = async () => {
    if (!currentQuestion) return
    setError(null)
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      setMicPermission('granted')
      chunksRef.current = []
      const recorder = new MediaRecorder(stream)
      mediaRecorderRef.current = recorder

      recorder.ondataavailable = (e) => {
        if (e.data.size > 0) chunksRef.current.push(e.data)
      }
      recorder.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop())
        const blob = new Blob(chunksRef.current, { type: recorder.mimeType || 'audio/webm' })
        await sendRecordedBlob(blob, currentQuestion.id)
      }

      recorder.start()
      setRecording(true)
    } catch {
      setMicPermission('denied')
      setError('Microphone permission denied or unavailable. Use the text fallback box below.')
    }
  }

  const stopRecording = () => {
    if (mediaRecorderRef.current && recording) {
      mediaRecorderRef.current.stop()
      setRecording(false)
    }
  }

  const handleTextSubmit = async (e) => {
    e.preventDefault()
    if (!currentQuestion || !textAnswer.trim()) return
    setProcessingStage('Evaluating text answer with Groq AI...')
    setError(null)
    try {
      const res = await apiRequest(`/interviews/${activeSession.id}/answer-text`, {
        method: 'POST',
        body: JSON.stringify({
          question_id: currentQuestion.id,
          transcript: textAnswer.trim(),
        }),
      })
      setTextAnswer('')
      await refreshActiveSession(activeSession.id)
      if (autoSpeak && res.next_question) {
        speakText(res.next_question.question_text)
      }
    } catch (err) {
      setError(err.message)
    } finally {
      setProcessingStage('')
    }
  }

  const handleFinalize = async () => {
    if (!activeSession) return
    setProcessingStage('Generating final interview report...')
    try {
      await apiRequest(`/interviews/${activeSession.id}/complete`, { method: 'POST' })
      await refreshActiveSession(activeSession.id)
    } catch (err) {
      setError(err.message)
    } finally {
      setProcessingStage('')
    }
  }

  const handleDownloadReport = async () => {
    if (!activeSession) return
    try {
      await downloadPdf(
        `/interviews/${activeSession.id}/report-pdf`,
        `campusmind_interview_${activeSession.category}.pdf`,
      )
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-ink">
            Voice Mock Interview Studio
          </h1>
          <p className="mt-1 text-sm text-ink-muted">
            Browser SpeechSynthesis + MediaRecorder + local faster-whisper STT + Groq AI evaluation (with text fallback).
          </p>
        </div>
        <div className="flex items-center gap-3 text-xs">
          <span
            className={`inline-flex items-center gap-1.5 rounded-xl border px-3 py-1.5 ${
              micPermission === 'granted'
                ? 'border-emerald-500/30 bg-emerald-500/15 text-emerald-300'
                : micPermission === 'denied'
                  ? 'border-rose-500/30 bg-rose-500/15 text-rose-300'
                  : 'border-line-strong bg-surface text-ink-secondary'
            }`}
          >
            {micPermission === 'denied' ? (
              <MicOff className="h-3.5 w-3.5" />
            ) : (
              <Mic className="h-3.5 w-3.5" />
            )}
            Mic: {micPermission}
          </span>
          <label className="flex cursor-pointer items-center gap-1.5 text-ink-secondary">
            <input
              type="checkbox"
              checked={autoSpeak}
              onChange={(e) => setAutoSpeak(e.target.checked)}
              className="rounded border-line-strong bg-input"
            />
            Auto-speak questions
          </label>
        </div>
      </div>

      {error && (
        <div className="cm-alert-error flex flex-wrap items-center justify-between gap-2 rounded-xl px-4 py-2.5 text-xs">
          <span>{error}</span>
          {error.includes('not currently available in the CampusMind company knowledge base') && (
            <button
              type="button"
              onClick={() => {
                setCompanyName('')
                startSessionRequest('')
              }}
              className="rounded-lg border border-accent/35 bg-accent/15 px-3 py-1 font-semibold text-accent-light transition hover:bg-accent/25"
            >
              Launch General Mock Interview Instead
            </button>
          )}
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-12">
        {/* Left: Start Session + Past Sessions */}
        <div className="space-y-4 lg:col-span-4">
          <form onSubmit={handleStartSession} className="cm-card space-y-3 p-4">
            <h2 className="text-sm font-semibold text-ink">Start New Mock Interview</h2>
            <div>
              <label className="mb-1 block text-xs text-ink-muted">Category</label>
              <select
                value={category}
                onChange={(e) => handleCategoryChange(e.target.value)}
                className="cm-input w-full rounded-xl px-3 py-2 text-xs"
              >
                <option value="technical">Technical Interview</option>
                <option value="hr">HR & Behavioral Interview</option>
                <option value="resume">Resume-Based Interview</option>
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs text-ink-muted">Topic / Focus</label>
              <input
                type="text"
                value={topic}
                onChange={(e) => setTopic(e.target.value)}
                className="cm-input w-full rounded-xl px-3 py-2 text-xs"
              />
            </div>
            <div className="grid grid-cols-2 gap-2">
              <div>
                <input
                  type="text"
                  list="kb-companies-list"
                  placeholder="Company KB (optional)"
                  value={companyName}
                  onChange={(e) => setCompanyName(e.target.value)}
                  className="cm-input w-full rounded-xl px-3 py-2 text-xs"
                />
                <datalist id="kb-companies-list">
                  {companies.map((c) => (
                    <option key={c.id} value={c.name} />
                  ))}
                </datalist>
              </div>
              <select
                value={totalQuestions}
                onChange={(e) => setTotalQuestions(Number(e.target.value))}
                className="cm-input rounded-xl px-3 py-2 text-xs"
              >
                <option value={3}>3 Questions</option>
                <option value={5}>5 Questions</option>
                <option value={7}>7 Questions</option>
              </select>
            </div>

            {resumes.length > 0 ? (
              <div>
                <label className="mb-1 block text-xs text-ink-muted">
                  {category === 'resume' ? 'Target Resume' : 'Include Resume Context (optional)'}
                </label>
                <select
                  value={resumeId}
                  onChange={(e) => setResumeId(e.target.value)}
                  className="cm-input w-full rounded-xl px-3 py-2 text-xs"
                >
                  {category !== 'resume' && <option value="">No resume context</option>}
                  {resumes.map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.original_filename}
                    </option>
                  ))}
                </select>
              </div>
            ) : (
              category === 'resume' && (
                <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-3 py-2.5 text-xs text-amber-200">
                  <p className="font-medium">No uploaded resume found.</p>
                  <p className="mt-0.5 text-[11px] text-amber-200/85">
                    Upload a PDF resume to unlock Resume-Based interviews.{' '}
                    <Link
                      to="/resume"
                      className="font-semibold underline hover:text-amber-100"
                    >
                      Go to Resume Analyzer →
                    </Link>
                  </p>
                </div>
              )
            )}

            <button
              type="submit"
              disabled={starting || (category === 'resume' && !resumeId)}
              className="cm-btn-primary flex w-full items-center justify-center gap-2 rounded-xl py-2.5 text-xs"
            >
              {starting ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Play className="h-4 w-4" />
              )}
              {starting ? 'Generating Questions...' : 'Launch Mock Interview'}
            </button>
          </form>

          <div className="cm-card space-y-2 p-4">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-ink-muted">
              Interview History
            </h3>
            {sessions.length === 0 ? (
              <p className="text-xs text-ink-subtle">No sessions yet.</p>
            ) : (
              sessions.map((s) => (
                <button
                  key={s.id}
                  type="button"
                  onClick={() => setActiveSession(s)}
                  className={`w-full rounded-xl border p-2.5 text-left text-xs transition ${
                    activeSession?.id === s.id
                      ? 'border-accent/60 bg-input text-ink'
                      : 'border-line bg-inset text-ink-secondary hover:border-line-hover hover:bg-input/60'
                  }`}
                >
                  <div className="flex items-center justify-between">
                    <span className="font-semibold uppercase">{s.category}</span>
                    <span
                      className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                        s.status === 'completed'
                          ? 'bg-emerald-500/15 text-emerald-300'
                          : 'bg-amber-500/15 text-amber-300'
                      }`}
                    >
                      {s.status}
                    </span>
                  </div>
                  <p className="mt-0.5 truncate text-[11px] text-ink-muted">
                    {s.topic || 'General'} ({s.questions?.filter((q) => q.response).length || 0}/
                    {s.total_questions})
                  </p>
                </button>
              ))
            )}
          </div>
        </div>

        {/* Right: Active Interview Runner / Report */}
        <div className="space-y-5 lg:col-span-8">
          {!activeSession ? (
            <div className="cm-card p-10 text-center text-sm text-ink-muted">
              Configure and launch a mock interview session on the left to begin.
            </div>
          ) : (
            <>
              {currentQuestion && activeSession.status !== 'completed' && (
                <div className="cm-card p-6">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="rounded-md border border-accent/30 bg-accent/15 px-2.5 py-1 text-xs font-semibold text-accent-light">
                      Question {currentQuestion.question_index + 1} of{' '}
                      {activeSession.total_questions}
                    </span>
                    <button
                      type="button"
                      onClick={() => speakText(currentQuestion.question_text)}
                      className="cm-btn-secondary inline-flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs"
                    >
                      <Volume2 className="h-3.5 w-3.5 text-accent-light" />
                      Speak Question
                    </button>
                  </div>

                  <p className="mt-4 text-base font-medium leading-relaxed text-ink">
                    {currentQuestion.question_text}
                  </p>
                  <p className="mt-1 text-xs text-ink-muted">
                    Focus: {currentQuestion.focus_area} • Difficulty: {currentQuestion.difficulty}
                  </p>

                  {/* Voice controls */}
                  <div className="mt-5 flex flex-wrap items-center gap-3">
                    {!recording ? (
                      <button
                        type="button"
                        disabled={Boolean(processingStage)}
                        onClick={startRecording}
                        className="inline-flex items-center gap-2 rounded-xl bg-rose-600 px-4 py-2.5 text-xs font-semibold text-white transition hover:bg-rose-500 disabled:opacity-50"
                      >
                        <Mic className="h-4 w-4" />
                        Record Spoken Answer
                      </button>
                    ) : (
                      <button
                        type="button"
                        onClick={stopRecording}
                        className="inline-flex animate-pulse items-center gap-2 rounded-xl bg-amber-500 px-4 py-2.5 text-xs font-semibold text-black"
                      >
                        <Square className="h-4 w-4" />
                        Stop & Submit Recording
                      </button>
                    )}

                    {processingStage && (
                      <span className="inline-flex items-center gap-2 text-xs text-accent-light">
                        <Loader2 className="h-4 w-4 animate-spin" />
                        {processingStage}
                      </span>
                    )}
                  </div>

                  {/* Text fallback */}
                  <form onSubmit={handleTextSubmit} className="mt-4 space-y-2 border-t border-line pt-4">
                    <label className="block text-[11px] font-medium text-ink-muted">
                      Text Fallback (if microphone is unavailable)
                    </label>
                    <div className="flex gap-2">
                      <textarea
                        rows={2}
                        value={textAnswer}
                        onChange={(e) => setTextAnswer(e.target.value)}
                        placeholder="Type your interview answer..."
                        className="cm-input flex-1 rounded-xl px-3 py-2 text-xs"
                      />
                      <button
                        type="submit"
                        disabled={Boolean(processingStage) || !textAnswer.trim()}
                        className="cm-btn-secondary inline-flex items-center gap-1.5 self-end rounded-xl px-3.5 py-2 text-xs font-semibold"
                      >
                        <Send className="h-3.5 w-3.5 text-accent-light" /> Submit
                      </button>
                    </div>
                  </form>
                </div>
              )}

              {/* Answered questions + Evaluations */}
              <div className="space-y-3">
                {activeSession.questions
                  ?.filter((q) => q.response)
                  .map((q) => (
                    <div key={q.id} className="cm-card p-5 text-xs">
                      <div className="flex items-start justify-between gap-2">
                        <p className="font-semibold text-ink">
                          Q{q.question_index + 1}: {q.question_text}
                        </p>
                        <span className="shrink-0 rounded-md border border-accent/30 bg-accent/15 px-2 py-0.5 font-bold text-accent-light">
                          {q.response.evaluation?.overall_score ?? '-'}/10
                        </span>
                      </div>
                      <p className="cm-panel mt-2 p-2.5 text-ink-secondary">
                        <strong className="text-ink-muted">
                          Your Answer ({q.response.input_mode}):
                        </strong>{' '}
                        {q.response.transcript}
                      </p>
                      {q.response.evaluation && (
                        <div className="mt-3 space-y-2">
                          <div className="flex flex-wrap gap-2 text-[11px] text-ink-muted">
                            <span>Relevance: {q.response.evaluation.relevance_score}</span>
                            <span>• Technical: {q.response.evaluation.technical_score}</span>
                            <span>• Clarity: {q.response.evaluation.clarity_score}</span>
                            <span>• Completeness: {q.response.evaluation.completeness_score}</span>
                            <span>• Communication: {q.response.evaluation.communication_score}</span>
                          </div>
                          <p className="text-ink-secondary">{q.response.evaluation.feedback_text}</p>
                        </div>
                      )}
                    </div>
                  ))}
              </div>

              {activeSession.status !== 'completed' &&
                activeSession.questions?.some((q) => q.response) && (
                  <button
                    type="button"
                    onClick={handleFinalize}
                    className="cm-btn-primary inline-flex items-center gap-2 rounded-xl px-4 py-2 text-xs"
                  >
                    <CheckCircle2 className="h-4 w-4" /> Finish & Generate Final Report
                  </button>
                )}

              {activeSession.final_report_json && (
                <div className="cm-card space-y-4 border-accent/40 p-6 text-xs">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div>
                      <h3 className="text-base font-bold text-ink">Final Interview Assessment</h3>
                      <p className="text-ink-muted">
                        Overall Score: {activeSession.final_report_json.overall_score}/10
                      </p>
                    </div>
                    <button
                      type="button"
                      onClick={handleDownloadReport}
                      className="cm-btn-primary inline-flex items-center gap-1.5 rounded-xl px-3.5 py-2 text-xs"
                    >
                      <Download className="h-4 w-4" /> Download Report PDF
                    </button>
                  </div>
                  <p className="leading-relaxed text-ink-secondary">
                    {activeSession.final_report_json.overall_summary}
                  </p>
                  <div className="grid gap-4 md:grid-cols-3">
                    <div>
                      <p className="font-semibold text-emerald-400">Strengths</p>
                      <ul className="mt-1 list-disc space-y-1 pl-4 text-ink-secondary">
                        {(activeSession.final_report_json.strengths || []).map((s, i) => (
                          <li key={i}>{s}</li>
                        ))}
                      </ul>
                    </div>
                    <div>
                      <p className="font-semibold text-amber-400">Areas to Improve</p>
                      <ul className="mt-1 list-disc space-y-1 pl-4 text-ink-secondary">
                        {(activeSession.final_report_json.areas_for_improvement || []).map(
                          (a, i) => (
                            <li key={i}>{a}</li>
                          ),
                        )}
                      </ul>
                    </div>
                    <div>
                      <p className="font-semibold text-accent-light">Recommendations</p>
                      <ul className="mt-1 list-disc space-y-1 pl-4 text-ink-secondary">
                        {(activeSession.final_report_json.recommendations || []).map((r, i) => (
                          <li key={i}>{r}</li>
                        ))}
                      </ul>
                    </div>
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  )
}
