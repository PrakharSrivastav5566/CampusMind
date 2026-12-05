# CampusMind

CampusMind is a campus placement preparation platform. Students can use a unified AI chat, explore company recruitment information, upload and ask questions about documents, analyze resumes, and practice interviews. Administrators can manage company knowledge documents.

## Features

- **Unified placement assistant** with conversation history and context for a selected company or personal document.
- **Company directory and preparation** with recruitment details and company knowledge base questions.
- **Resume tools** for upload, analysis, listing, and management.
- **Document workspace** for PDF upload, processing, summaries, document questions, and downloadable summary PDFs.
- **Mock interviews** with text or audio answers, speech transcription, live WebSocket sessions, and PDF reports.
- **Authentication and roles** with JWT-backed student accounts and administrator-only document management.
- **Usage summary** and backend/database health endpoints.

## Tech stack

| Area | Technologies |
| --- | --- |
| Frontend | React 19, Vite 8, React Router, Tailwind CSS 4, React Markdown, Lucide |
| Backend | Python 3.12, FastAPI, Pydantic Settings, Uvicorn |
| AI orchestration | LangGraph and Groq API; deterministic routing/handling is also used in the agent workflow |
| Embeddings and speech | Sentence Transformers (`all-MiniLM-L6-v2` by default), faster-whisper |
| Data | PostgreSQL 16 with pgvector, SQLAlchemy, Alembic |
| Documents and media | PyMuPDF, Tesseract OCR, Pillow, ReportLab, FFmpeg |
| Local development | Docker Compose |

## Repository layout

```text
CampusMind/
├── backend/
│   ├── app/
│   │   ├── agents/       # Coordinator and specialist agents, routing, shared state
│   │   ├── api/          # FastAPI dependencies and route handlers
│   │   ├── core/         # Settings, security, logging
│   │   ├── db/           # SQLAlchemy models, sessions, metadata
│   │   ├── schemas/      # Request and response schemas
│   │   ├── services/     # LLM, RAG, embeddings, documents, storage, voice, PDFs
│   │   ├── utils/        # Parsing and company matching helpers
│   │   ├── main.py       # FastAPI application
│   │   ├── seed.py       # Admin and sample company seed commands
│   │   └── import_initial_company_pdfs.py
│   ├── alembic/          # Database migrations
│   ├── tests/            # Backend test suite
│   ├── Dockerfile
│   ├── alembic.ini
│   ├── pyproject.toml
│   └── requirements.txt
├── database/init/        # First-start PostgreSQL initialization (pgvector)
├── frontend/
│   ├── src/
│   │   ├── api/          # Backend API client
│   │   ├── components/   # Shared UI components
│   │   ├── context/      # Authentication context
│   │   └── pages/        # Application screens
│   ├── Dockerfile
│   ├── package.json
│   └── vite.config.js
├── scripts/              # PostgreSQL backup and restore utilities
├── storage/
│   ├── uploads/          # User and company document uploads (ignored by Git)
│   └── generated/        # Generated files (ignored by Git)
├── backups/              # Database backup output (ignored by Git)
├── docker-compose.yml
└── .gitignore              # Local secrets, generated data, caches, backups
```

## Requirements

- Docker Desktop or Docker Engine with the Docker Compose plugin
- A Groq API key for LLM-powered responses (optional for startup; some app flows may have reduced AI capability without it)
- Internet access on first startup for container packages and local model downloads

The Compose stack runs PostgreSQL with pgvector, the FastAPI backend, and the Vite frontend. The backend image also installs Tesseract and FFmpeg for OCR and audio processing. Sentence Transformer and Whisper models are cached in a Docker volume after download.

## Run locally with Docker Compose

From the repository root:

1. Optionally create a `.env` file. Compose has development defaults, but set secrets and any non-default values in `.env` (never commit it):

   ```dotenv
   POSTGRES_DB=campusmind
   POSTGRES_USER=campusmind
   POSTGRES_PASSWORD=replace_with_a_local_password
   POSTGRES_PORT=5432

   BACKEND_PORT=8000
   FRONTEND_PORT=5173
   APP_ENV=development
   GROQ_API_KEY=your_groq_api_key
   GROQ_MODEL=openai/gpt-oss-120b
   GROQ_REASONING_EFFORT=low
   JWT_SECRET_KEY=replace_with_a_random_secret_at_least_32_bytes
   JWT_EXPIRE_MINUTES=1440
   MAX_UPLOAD_SIZE_MB=20
   EMBEDDING_MODEL_NAME=sentence-transformers/all-MiniLM-L6-v2
   WHISPER_MODEL_SIZE=base
   CORS_ORIGINS=http://localhost:5173
   ```

   At minimum, replace the development database password and JWT secret for any shared or deployed environment. `GROQ_API_KEY` can be left empty if you are only bringing up the services.

2. Build and start the services:

   ```bash
   docker compose up --build -d
   ```

3. Apply database migrations:

   ```bash
   docker compose exec backend alembic upgrade head
   ```

4. Open the app and API documentation:

   - Frontend: <http://localhost:5173>
   - API docs: <http://localhost:8000/docs>
   - Health: <http://localhost:8000/health>

The database initialization script enables the `vector` extension when the PostgreSQL data volume is created for the first time. Alembic migrations create and evolve the application tables. The health endpoint reports database and pgvector readiness.

To follow logs or stop the stack:

```bash
docker compose logs -f backend
docker compose down
```

`docker compose down` keeps the database and model cache volumes. To remove persisted database contents as well, `docker compose down -v` deletes the Compose volumes.

## First account and optional seed data

Create a regular student account through the app's registration screen. To provision an administrator, run the seed command inside the backend container:

```bash
docker compose exec backend python -m app.seed --admin-email admin@example.com --admin-password 'replace-this-password' --admin-name 'CampusMind Admin'
```

Seed the sample company records (currently TCS and Infosys):

```bash
docker compose exec backend python -m app.seed --sample-companies
```

These options can be combined in one command. Store credentials securely and rotate development credentials before using the system in a shared environment.

## Run components without Docker

Docker Compose is the recommended path because it also configures PostgreSQL/pgvector, OCR, and audio dependencies. For component-level development, start a PostgreSQL 16 server with pgvector, create the `vector` extension, and configure the backend environment variables described above with `POSTGRES_HOST=localhost`.

Backend (from `backend/`):

```bash
python -m venv .venv
# Activate the virtual environment, then:
pip install -r requirements.txt
alembic upgrade head
uvicorn app.main:app --reload
```

Frontend (from `frontend/`):

```bash
npm ci
npm run dev
```

The Vite development server defaults to port 5173. When running the frontend outside Docker, configure its API client/base URL as appropriate for your local backend; Compose supplies `VITE_BACKEND_URL` for the containerized setup.

## API areas

All routes are served by the backend at `http://localhost:8000` and most application routes require a bearer token. The interactive OpenAPI page at `/docs` is the source of truth for request and response schemas.

| Prefix / path | Purpose |
| --- | --- |
| `/health`, `/` | Backend and database readiness/service metadata |
| `/auth` | Register, login, and current user profile |
| `/conversations` | Unified chat conversations and messages |
| `/companies` | Company records, company questions, and admin company-document management |
| `/resumes` | Resume upload, analysis, listing, and deletion |
| `/documents` | Personal documents, Q&A, summaries, and summary PDF downloads |
| `/interviews` | Interview sessions, text/audio answers, WebSocket sessions, and PDF reports |
| `/usage` | Usage summary |

## Database migrations

Migrations are managed with Alembic. Run them after the database is available and whenever a new migration is added:

```bash
docker compose exec backend alembic upgrade head
```

Migration files live in `backend/alembic/versions/`. The PostgreSQL initialization SQL in `database/init/` runs only when the database data directory is initialized; it enables pgvector, not the application schema.

## Tests and build

Backend tests use pytest:

```bash
cd backend
pytest
```

Build the frontend production bundle:

```bash
cd frontend
npm ci
npm run build
```

Some backend tests require database and model/service configuration. Use a dedicated test database and test configuration when running tests; do not point destructive test workflows at valuable data.

## Backups and restore

PowerShell helpers use `pg_dump` and `pg_restore` inside the Compose PostgreSQL container. Backups are PostgreSQL custom-format `.dump` files stored under `backups/` by default; uploaded files under `storage/` are not included.

```powershell
.\scripts\backup-db.ps1
.\scripts\backup-db.ps1 -OutputPath .\backups\before-change.dump
.\scripts\restore-db.ps1 -BackupFile .\backups\before-change.dump
```

Restore recreates the target database. Review the prompts and selected target carefully before confirming. Pass `-TargetDb campusmind_restore_test` to restore into a separate database; `-Yes` skips the confirmation prompt. Backups and uploaded documents are excluded from Git.

## Configuration reference

| Variable | Purpose | Default |
| --- | --- | --- |
| `APP_ENV` | Runtime environment label | `development` |
| `POSTGRES_HOST` | Database hostname (Compose uses `postgres`) | `postgres` |
| `POSTGRES_PORT` | Database port | `5432` |
| `POSTGRES_DB` | Database name | `campusmind` |
| `POSTGRES_USER` | Database username | `campusmind` |
| `POSTGRES_PASSWORD` | Database password | Set a local value; Compose fallback is development-only |
| `GROQ_API_KEY` | Groq API key for LLM requests | Empty |
| `GROQ_MODEL` | Model identifier sent to Groq | `openai/gpt-oss-120b` |
| `GROQ_REASONING_EFFORT` | Reasoning effort setting | `low` |
| `JWT_SECRET_KEY` | Secret used to sign authentication tokens | Replace the development fallback |
| `JWT_EXPIRE_MINUTES` | JWT lifetime | `1440` |
| `MAX_UPLOAD_SIZE_MB` | Maximum upload size | `20` |
| `EMBEDDING_MODEL_NAME` | Sentence Transformer model | `sentence-transformers/all-MiniLM-L6-v2` |
| `WHISPER_MODEL_SIZE` | faster-whisper model size | `base` |
| `STORAGE_DIR` | Backend file storage path | `/app/storage` in Compose |
| `CORS_ORIGINS` | Comma-separated allowed browser origins | `http://localhost:5173` |
| `FRONTEND_PORT` | Host port for frontend | `5173` |
| `BACKEND_PORT` | Host port for API | `8000` |
| `POSTGRES_PORT` | Host port for PostgreSQL | `5432` |

## Notes

- Keep `.env`, credentials, uploaded documents, generated files, database backups, and model cache data out of version control.
- The initial company seed data is example content and should be checked and updated before relying on it for current recruitment information.
- The Compose file mounts source directories for local development and runs the backend with Uvicorn reload enabled.

