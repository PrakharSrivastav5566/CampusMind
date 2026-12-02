import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import AppShell from './components/AppShell'
import { AuthProvider, useAuth } from './context/AuthContext'
import AdminDocumentsPage from './pages/AdminDocumentsPage'
import AuthPage from './pages/AuthPage'
import ChatPage from './pages/ChatPage'
import CompaniesPage from './pages/CompaniesPage'
import DashboardPage from './pages/DashboardPage'
import DocumentsPage from './pages/DocumentsPage'
import InterviewPage from './pages/InterviewPage'
import ResumePage from './pages/ResumePage'

function ProtectedRoute({ children }) {
  const { user, loading } = useAuth()
  if (loading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-canvas text-sm text-ink-muted">
        Loading CampusMind...
      </div>
    )
  }
  if (!user) {
    return <Navigate to="/auth" replace />
  }
  return children
}

function AdminRoute({ children }) {
  const { user } = useAuth()
  if (user?.role !== 'admin') {
    return <Navigate to="/" replace />
  }
  return children
}

export default function App() {
  return (
    <AuthProvider>
      <BrowserRouter>
        <Routes>
          <Route path="/auth" element={<AuthPage />} />
          <Route
            element={
              <ProtectedRoute>
                <AppShell />
              </ProtectedRoute>
            }
          >
            <Route path="/" element={<DashboardPage />} />
            <Route path="/chat" element={<ChatPage />} />
            <Route path="/companies" element={<CompaniesPage />} />
            <Route
              path="/admin/documents"
              element={
                <AdminRoute>
                  <AdminDocumentsPage />
                </AdminRoute>
              }
            />
            <Route path="/resume" element={<ResumePage />} />
            <Route path="/documents" element={<DocumentsPage />} />
            <Route path="/interviews" element={<InterviewPage />} />
          </Route>
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </BrowserRouter>
    </AuthProvider>
  )
}
