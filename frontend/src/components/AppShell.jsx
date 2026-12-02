import { useState } from 'react'
import { NavLink, Outlet, useNavigate } from 'react-router-dom'
import {
  Building2,
  FileSearch,
  FileText,
  GraduationCap,
  LayoutDashboard,
  LogOut,
  Menu,
  MessageSquare,
  Mic,
  ShieldCheck,
  X,
} from 'lucide-react'
import { useAuth } from '../context/AuthContext'

const NAV_ITEMS = [
  { to: '/', label: 'Dashboard', icon: LayoutDashboard, end: true },
  { to: '/chat', label: 'Placement Chat', icon: MessageSquare },
  { to: '/companies', label: 'Company Prep', icon: Building2 },
  { to: '/admin/documents', label: 'Admin KB Docs', icon: ShieldCheck, adminOnly: true },
  { to: '/resume', label: 'Resume Analyzer', icon: FileSearch },
  { to: '/documents', label: 'Documents', icon: FileText },
  { to: '/interviews', label: 'Voice Interview', icon: Mic },
]

export default function AppShell() {
  const { user, logout } = useAuth()
  const navigate = useNavigate()
  const [mobileOpen, setMobileOpen] = useState(false)

  const handleLogout = () => {
    logout()
    navigate('/auth')
  }

  const navContent = (
    <div className="flex h-full flex-col justify-between">
      <div>
        <div className="flex items-center gap-2.5 border-b border-line px-4 py-4">
          <div className="cm-brand-badge flex h-9 w-9 items-center justify-center rounded-xl">
            <GraduationCap className="h-5 w-5" />
          </div>
          <div>
            <p className="text-sm font-semibold tracking-tight text-ink">CampusMind</p>
            <p className="text-[11px] text-ink-muted">Multi-Agent Placement AI</p>
          </div>
        </div>

        <nav className="mt-3 space-y-1 px-2.5">
          {NAV_ITEMS.filter((item) => !item.adminOnly || user?.role === 'admin').map(
            ({ to, label, icon: Icon, end }) => (
              <NavLink
                key={to}
                to={to}
                end={end}
                onClick={() => setMobileOpen(false)}
                className={({ isActive }) =>
                  `group flex items-center gap-3 rounded-xl px-3 py-2 text-sm font-medium transition ${
                    isActive
                      ? 'cm-nav-active'
                      : 'border border-transparent text-ink-muted hover:bg-surface/65 hover:text-ink'
                  }`
                }
              >
                {({ isActive }) => (
                  <>
                    <Icon
                      className={`h-4 w-4 shrink-0 transition ${
                        isActive ? 'text-accent-light' : 'text-ink-subtle group-hover:text-ink-secondary'
                      }`}
                    />
                    <span>{label}</span>
                  </>
                )}
              </NavLink>
            ),
          )}
        </nav>
      </div>

      <div className="border-t border-line p-3">
        <div className="mb-2.5 rounded-xl border border-line bg-canvas px-3 py-2.5">
          <p className="truncate text-xs font-semibold text-ink">{user?.full_name}</p>
          <div className="mt-0.5 flex items-center justify-between gap-2">
            <p className="truncate text-[11px] text-ink-muted">{user?.email}</p>
            <span className="rounded-md border border-accent/30 bg-accent/15 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-accent-light">
              {user?.role}
            </span>
          </div>
        </div>
        <button
          type="button"
          onClick={handleLogout}
          className="cm-btn-secondary flex w-full items-center justify-center gap-2 rounded-xl px-3 py-2 text-xs"
        >
          <LogOut className="h-3.5 w-3.5 text-ink-muted" />
          Sign Out
        </button>
      </div>
    </div>
  )

  return (
    <div className="flex min-h-screen bg-canvas text-ink">
      {/* Desktop sidebar */}
      <aside className="hidden w-64 shrink-0 border-r border-line bg-sidebar lg:block">
        {navContent}
      </aside>

      {/* Mobile sidebar drawer */}
      {mobileOpen && (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <div
            className="fixed inset-0 bg-black/75 backdrop-blur-xs"
            onClick={() => setMobileOpen(false)}
          />
          <aside className="relative z-10 w-64 border-r border-line bg-sidebar">
            <button
              type="button"
              aria-label="Close navigation"
              onClick={() => setMobileOpen(false)}
              className="absolute right-3 top-4 rounded-lg p-1 text-ink-muted transition hover:bg-surface hover:text-ink"
            >
              <X className="h-5 w-5" />
            </button>
            {navContent}
          </aside>
        </div>
      )}

      <div className="flex min-w-0 flex-1 flex-col bg-canvas">
        <header className="flex h-14 items-center justify-between border-b border-line bg-sidebar px-4 lg:hidden">
          <div className="flex items-center gap-2.5">
            <div className="cm-brand-badge flex h-7 w-7 items-center justify-center rounded-lg">
              <GraduationCap className="h-4 w-4" />
            </div>
            <span className="text-sm font-semibold text-ink">CampusMind</span>
          </div>
          <button
            type="button"
            aria-label="Open navigation"
            onClick={() => setMobileOpen(true)}
            className="cm-btn-secondary rounded-lg p-1.5 text-ink"
          >
            <Menu className="h-5 w-5" />
          </button>
        </header>

        <main className="min-w-0 flex-1">
          <Outlet />
        </main>
      </div>
    </div>
  )
}
