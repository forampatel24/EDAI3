# EduGen – Curriculum-Grounded RAG System

## 1. Project Overview

EduGen is a curriculum-grounded educational content generation system built using Retrieval-Augmented Generation (RAG).

It enables teachers to upload approved academic resources and allows students and teachers to generate educational content grounded in those resources.

The system includes document ingestion, semantic retrieval, AI-based generation, evidence validation, citation references, classroom management, adaptive learning, and reusable educational content.

## 2. Technology Stack

| Component | Technology |
|---|---|
| Frontend | React, Vite |
| Backend | Python, FastAPI |
| Database | SQLite |
| Vector Database | ChromaDB |
| Embedding Model | Sentence Transformers – all-MiniLM-L6-v2 |
| LLM Providers | Google Gemini, Groq, OpenAI |
| Document Processing | PyMuPDF, pypdf |
| Authentication | JWT, bcrypt |

## 3. System Requirements

Before installation, ensure the following are available:

- Python and pip
- Node.js and npm
- Git
- An API key from a supported LLM provider (optional for mock mode)

## 4. Project Installation

### Step 1: Clone the Repository

```bash
git clone <repository-url>
cd EDAI3
```

### Step 2: Backend Configuration

Navigate to the backend directory:

```bash
cd backend
```

Create a Python virtual environment:

```bash
python -m venv .venv
```

Activate the environment.

**Windows:**
```bash
.venv\Scripts\activate
```

**Linux/macOS:**
```bash
source .venv/bin/activate
```

Install dependencies:

```bash
pip install -r requirements.txt
```

### Step 3: Configure Environment Variables

Create a `.env` file inside the `backend` directory.

Copy the example configuration:

```bash
# Windows
copy .env.example .env

# Linux/macOS
cp .env.example .env
```

Update the `.env` file according to the environment and selected LLM provider.

### Step 4: Frontend Configuration

Open a new terminal and navigate to the frontend directory:

```bash
cd frontend
```

Install dependencies:

```bash
npm install
```

For local development, the frontend connects to the backend at `http://localhost:8000` by default.

If the backend is hosted at another URL, create a `.env` file in the frontend directory and configure:

```env
VITE_API_URL=http://your-backend-host:8000
```

Restart the Vite development server after changing this value.

## 5. Environment Configuration

The application uses environment variables to manage application settings, database connections, authentication, file storage, and LLM integration.

### 5.1 Backend Environment Variables

The following variables are supported by the backend configuration.

| Variable | Description | Default / Example |
|---|---|---|
| `SECRET_KEY` | JWT signing key | Auto-generated if unset or placeholder |
| `ALGORITHM` | JWT signing algorithm | `HS256` |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Authentication token validity | `1440` |
| `DATABASE_URL` | Database connection URL | SQLite database |
| `UPLOAD_DIR` | Uploaded document storage directory | `backend/uploads` |
| `CHROMA_DIR` | ChromaDB persistent storage directory | `backend/chroma_db` |
| `CORS_ORIGINS` | Allowed frontend origins | Localhost frontend URLs |
| `LLM_PROVIDER` | Selected language model provider | `gemini` |
| `GEMINI_API_KEY` | Google Gemini API key | Provider API key |
| `GROQ_API_KEY` | Groq API key | Provider API key |
| `OPENAI_API_KEY` | OpenAI API key | Provider API key |
| `GEMINI_MODEL` | Gemini model identifier | `gemini-flash-latest` |
| `GROQ_MODEL` | Groq model identifier | `openai/gpt-oss-20b` |
| `OPENAI_MODEL` | OpenAI model identifier | `gpt-4o-mini` |
| `EMBEDDING_MODEL` | Text embedding model | `sentence-transformers/all-MiniLM-L6-v2` |

### 5.2 LLM Provider Configuration

The application supports three LLM providers:

- Google Gemini
- Groq
- OpenAI

Select the provider using:

```env
LLM_PROVIDER=gemini
```

Add the corresponding API key:

**Google Gemini**
```env
LLM_PROVIDER=gemini
GEMINI_API_KEY=your-gemini-api-key
```

**Groq**
```env
LLM_PROVIDER=groq
GROQ_API_KEY=your-groq-api-key
```

**OpenAI**
```env
LLM_PROVIDER=openai
OPENAI_API_KEY=your-openai-api-key
```

Only the API key corresponding to the selected provider is required.

If no API key is configured, the application supports mock grounded generation for demonstration purposes.

### 5.3 Database Configuration

The application uses SQLite for relational data storage.

Default configuration:

```env
DATABASE_URL=sqlite:///./edai3.db
```

The database stores application information such as user accounts, collections, documents, classroom data, and generated content.

For production deployment, the company may configure a suitable database connection according to its infrastructure requirements.

### 5.4 Vector Database Configuration

ChromaDB is used for storing document embeddings and supporting semantic retrieval.

Default configuration:

```env
CHROMA_DIR=chroma_db
```

The vector database maintains indexed document chunks and associated metadata required for retrieval and source referencing.

### 5.5 File Storage Configuration

Uploaded educational documents are stored locally.

Default configuration:

```env
UPLOAD_DIR=uploads
```

Ensure the application has permission to read and write to this directory.

### 5.6 CORS Configuration

Configure the allowed frontend origins using:

```env
CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173
```

For deployment, replace or extend these values with the authorized frontend URLs.

## 6. Running the Application

### Start Backend

From the backend directory:

```bash
uvicorn main:app --reload --port 8000
```

Backend URL:

http://localhost:8000

API documentation:

http://localhost:8000/docs

### Start Frontend

From the frontend directory:

```bash
npm run dev
```

Frontend URL:

http://localhost:5173

### Windows Quick Start

From the repository root, the following scripts are also available:

```bash
start_backend.bat
```

```bash
start_frontend.bat
```

Run them in separate terminals.

## 7. Application Workflow

### Teacher Workflow

1. Register or log in as a teacher.
2. Create subject-wise collections.
3. Upload academic PDFs and reference documents.
4. Generate educational content.
5. Review generated material and supporting evidence.
6. Manage classroom activities, assessments, and reusable content.

### Student Workflow

1. Register or log in as a student.
2. Browse available academic collections.
3. Select a relevant subject or collection.
4. Generate revision notes, explanations, and practice material.
5. Attempt available quizzes and classroom activities.
6. Review feedback and learning progress.

## 8. Important Configuration and Security Notes

- Never commit the actual `.env` file to version control.
- Do not share API keys or JWT signing secrets publicly.
- Use a unique, securely managed JWT signing key in production.
- Restrict CORS origins to authorized frontend domains.
- Configure appropriate database backups and persistent storage.
- Protect uploaded academic documents and user information.
- Review file access controls before exposing the application publicly.
- Use HTTPS and production-grade server configuration when deploying outside localhost.
- Do not use demonstration credentials in production.

## 9. Evaluation

The project includes an evaluation module.

From the repository root, run:

```bash
evaluate.bat
```

Additional evaluation options are available through:

```bash
evaluate.bat --help
```

The evaluation module supports assessment of retrieval and generation quality using the configured evaluation dataset and available judging methods.

## 10. Troubleshooting

| Issue | Possible Resolution |
|---|---|
| Backend fails to start | Verify Python dependencies and virtual environment |
| Frontend cannot connect to backend | Check `VITE_API_URL` and backend status |
| LLM generation fails | Verify provider selection and API key |
| Document upload fails | Check file format and upload-directory permissions |
| ChromaDB errors | Verify vector storage directory permissions |
| Authentication errors | Check database availability and JWT configuration |
| CORS errors | Verify the frontend URL in `CORS_ORIGINS` |

## 11. Project Directory Structure

```text
EDAI3/
├── backend/
│   ├── app/
│   │   ├── routers/
│   │   └── services/
│   ├── evals/
│   ├── tests/
│   ├── main.py
│   ├── requirements.txt
│   ├── .env.example
│   └── evaluate.py
├── frontend/
│   ├── src/
│   ├── package.json
│   └── vite.config.js
├── docs/
├── README.md
├── start_backend.bat
├── start_frontend.bat
└── evaluate.bat
```

## 12. Maintenance and Handover

The receiving development team should review the following before production deployment:

1. Environment-specific configuration.
2. Database selection and migration strategy.
3. API key management.
4. Persistent storage and backup strategy.
5. Authentication and authorization.
6. File access and data privacy.
7. Deployment infrastructure.
8. Logging, monitoring, and error handling.

**Note:** The current implementation is configured for local development and demonstration. Production deployment may require infrastructure-specific configuration and additional security hardening.
