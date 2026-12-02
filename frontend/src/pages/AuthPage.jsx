import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { GraduationCap, Lock, Mail, User } from 'lucide-react'
import { useAuth } from '../context/AuthContext'

export default function AuthPage() {
  const { login, register } = useAuth()
  const navigate = useNavigate()
  const [mode, setMode] = useState('login')
  const [email, setEmail] = useState('')
  const [fullName, setFullName] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState(null)
  const [submitting, setSubmitting] = useState(false)

  const handleSubmit = async (e) => {
    e.preventDefault()
    setError(null)
    setSubmitting(true)
    try {
      if (mode === 'login') {
        await login(email, password)
      } else {
        await register(email, fullName, password)
      }
      navigate('/')
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Authentication failed')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-canvas p-6">
      <div className="cm-card w-full max-w-md p-8 shadow-2xl shadow-black/40">
        <div className="flex items-center gap-3.5">
          <div className="cm-brand-badge flex h-11 w-11 items-center justify-center rounded-xl">
            <GraduationCap className="h-6 w-6" />
          </div>
          <div>
            <h1 className="text-xl font-bold tracking-tight text-ink">CampusMind</h1>
            <p className="text-xs text-ink-muted">Multi-Agent Campus Placement Preparation</p>
          </div>
        </div>

        <div className="mt-6 grid grid-cols-2 gap-1 rounded-xl border border-line bg-canvas p-1">
          <button
            type="button"
            onClick={() => {
              setMode('login')
              setError(null)
            }}
            className={`rounded-lg py-2 text-xs font-semibold transition ${
              mode === 'login'
                ? 'cm-tab-active'
                : 'text-ink-muted hover:text-ink'
            }`}
          >
            Sign In
          </button>
          <button
            type="button"
            onClick={() => {
              setMode('register')
              setError(null)
            }}
            className={`rounded-lg py-2 text-xs font-semibold transition ${
              mode === 'register'
                ? 'cm-tab-active'
                : 'text-ink-muted hover:text-ink'
            }`}
          >
            Student Sign Up
          </button>
        </div>

        <form onSubmit={handleSubmit} className="mt-5 space-y-4">
          {mode === 'register' && (
            <div>
              <label className="mb-1.5 block text-xs font-medium text-ink-secondary">
                Full Name
              </label>
              <div className="relative">
                <User className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-ink-subtle" />
                <input
                  type="text"
                  required
                  minLength={2}
                  value={fullName}
                  onChange={(e) => setFullName(e.target.value)}
                  placeholder="Aarav Sharma"
                  className="cm-input w-full rounded-xl py-2 pl-9 pr-3 text-sm"
                />
              </div>
            </div>
          )}

          <div>
            <label className="mb-1.5 block text-xs font-medium text-ink-secondary">
              Email Address
            </label>
            <div className="relative">
              <Mail className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-ink-subtle" />
              <input
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="student@university.edu"
                className="cm-input w-full rounded-xl py-2 pl-9 pr-3 text-sm"
              />
            </div>
          </div>

          <div>
            <label className="mb-1.5 block text-xs font-medium text-ink-secondary">
              Password
            </label>
            <div className="relative">
              <Lock className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-ink-subtle" />
              <input
                type="password"
                required
                minLength={mode === 'register' ? 8 : 1}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder={mode === 'register' ? 'Minimum 8 characters' : 'Enter password'}
                className="cm-input w-full rounded-xl py-2 pl-9 pr-3 text-sm"
              />
            </div>
          </div>

          {error && (
            <div className="cm-alert-error rounded-xl px-3.5 py-2.5 text-xs">
              {error}
            </div>
          )}

          <button
            type="submit"
            disabled={submitting}
            className="cm-btn-primary w-full rounded-xl py-2.5 text-sm"
          >
            {submitting
              ? 'Please wait...'
              : mode === 'login'
                ? 'Sign In to CampusMind'
                : 'Create Student Account'}
          </button>
        </form>
      </div>
    </main>
  )
}
