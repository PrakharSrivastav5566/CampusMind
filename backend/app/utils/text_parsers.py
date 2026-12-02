"""Deterministic text parsing and utility helpers."""

import ast
import operator
import re
from typing import Any

SECTION_HEADINGS: dict[str, tuple[str, ...]] = {
    "summary": ("summary", "objective", "career objective", "profile", "about me"),
    "education": ("education", "academic", "qualifications", "academic background"),
    "skills": ("skills", "technical skills", "technologies", "core competencies", "tech stack"),
    "experience": ("experience", "work experience", "internship", "internships", "employment"),
    "projects": ("projects", "academic projects", "personal projects", "key projects"),
    "certifications": ("certifications", "certificates", "licenses", "courses"),
    "achievements": ("achievements", "awards", "honors", "accomplishments", "extracurricular"),
}

KNOWN_SKILLS: tuple[str, ...] = (
    "Python", "Java", "C++", "C", "JavaScript", "TypeScript", "Go", "Rust", "SQL",
    "React", "Next.js", "Angular", "Vue", "Node.js", "Express", "FastAPI", "Django", "Flask",
    "Spring Boot", "Tailwind CSS", "HTML", "CSS",
    "PostgreSQL", "MySQL", "MongoDB", "Redis", "SQLite", "pgvector",
    "Docker", "Kubernetes", "AWS", "GCP", "Azure", "Linux", "Git", "GitHub", "CI/CD",
    "Machine Learning", "Deep Learning", "NLP", "LangGraph", "LangChain", "PyTorch",
    "TensorFlow", "Scikit-learn", "Pandas", "NumPy", "FastAPI", "REST API", "GraphQL",
    "Data Structures", "Algorithms", "System Design", "OOP", "DBMS", "Operating Systems",
    "Computer Networks",
)

_BINARY_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def safe_eval_arithmetic(expression: str) -> float | None:
    """Safely evaluate basic arithmetic expressions without invoking an LLM."""
    cleaned = expression.strip()
    if not cleaned or len(cleaned) > 100:
        return None
    if not re.fullmatch(r"[0-9+\-*/().%\s^]+", cleaned):
        return None
    cleaned = cleaned.replace("^", "**")

    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            return _UNARY_OPS[type(node.op)](_eval(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in _BINARY_OPS:
            right = _eval(node.right)
            if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0:
                raise ZeroDivisionError("division by zero")
            if isinstance(node.op, ast.Pow) and abs(right) > 100:
                raise ValueError("exponent too large")
            return _BINARY_OPS[type(node.op)](_eval(node.left), right)
        raise ValueError("Unsupported arithmetic node")

    try:
        tree = ast.parse(cleaned, mode="eval")
        return _eval(tree)
    except Exception:
        return None


def parse_resume_deterministically(raw_text: str) -> dict[str, Any]:
    """Extract resume sections, known technical skills, and completeness metrics deterministically."""
    lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    sections: dict[str, list[str]] = {key: [] for key in SECTION_HEADINGS}
    sections["other"] = []

    current_section = "other"
    for line in lines:
        normalized = re.sub(r"[^a-z\s]", "", line.lower()).strip()
        matched_section = None
        if len(line) <= 60:
            for sec_name, aliases in SECTION_HEADINGS.items():
                if normalized in aliases or any(normalized.startswith(a + " ") for a in aliases):
                    matched_section = sec_name
                    break
        if matched_section:
            current_section = matched_section
            continue
        sections[current_section].append(line)

    parsed_sections = {
        key: "\n".join(val).strip()
        for key, val in sections.items()
        if val
    }

    # Extract skills deterministically via boundary-safe regex
    extracted_skills: list[str] = []
    for skill in KNOWN_SKILLS:
        pattern = r"(?<![A-Za-z0-9])" + re.escape(skill) + r"(?![A-Za-z0-9])"
        if re.search(pattern, raw_text, flags=re.IGNORECASE):
            extracted_skills.append(skill)

    # Contact & link indicators
    has_email = bool(re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", raw_text))
    has_phone = bool(re.search(r"(\+?\d[\d\s\-]{8,14}\d)", raw_text))
    has_github_or_linkedin = bool(re.search(r"(github\.com|linkedin\.com)", raw_text, re.IGNORECASE))

    expected_sections = ["education", "skills", "projects", "experience"]
    missing_sections = [sec for sec in expected_sections if sec not in parsed_sections]

    return {
        "sections": parsed_sections,
        "skills": extracted_skills,
        "missing_sections": missing_sections,
        "contact_checks": {
            "has_email": has_email,
            "has_phone": has_phone,
            "has_github_or_linkedin": has_github_or_linkedin,
        },
        "word_count": len(raw_text.split()),
    }


def slugify(value: str) -> str:
    """Create URL-safe lowercase slug."""
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "item"


_BRANCH_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("CSE", re.compile(r"\b(?:CSE|Computer\s+Science(?:\s+(?:&|and)\s+Engineering)?)\b", re.IGNORECASE)),
    ("IT", re.compile(r"\bIT\b|\bInformation\s+Technology\b")),
    ("ECE", re.compile(r"\b(?:ECE|Electronics\s+(?:&|and)\s+Communication(?:\s+Engineering)?)\b", re.IGNORECASE)),
    ("EEE", re.compile(r"\b(?:EEE|Electrical\s+(?:&|and)\s+Electronics(?:\s+Engineering)?)\b", re.IGNORECASE)),
    ("MECH", re.compile(r"\b(?:MECH|Mechanical\s+Engineering)\b", re.IGNORECASE)),
    ("CIVIL", re.compile(r"\b(?:CIVIL|Civil\s+Engineering)\b", re.IGNORECASE)),
    ("AI/ML", re.compile(r"\b(?:AIML|AI/ML|Artificial\s+Intelligence(?:\s+(?:&|and)\s+Machine\s+Learning)?)\b", re.IGNORECASE)),
    ("DS", re.compile(r"\bData\s+Science\s+(?:Engineering|Branch|B\.?\s*Tech)\b", re.IGNORECASE)),
)


def extract_student_academic_profile(raw_text: str) -> dict[str, Any]:
    """Deterministically extract CGPA and academic branch codes from resume text."""
    text = raw_text or ""
    cgpa: float | None = None

    cgpa_patterns = (
        re.compile(r"\b(?:CGPA|C\.G\.P\.A\.|GPA)\s*[:=\-]?\s*(\d{1,2}(?:\.\d{1,2})?)\b", re.IGNORECASE),
        re.compile(r"\b(\d\.\d{1,2})\s*/\s*10(?:\.0+)?\b"),
    )
    for pat in cgpa_patterns:
        match = pat.search(text)
        if match:
            try:
                val = float(match.group(1))
                if 0.0 < val <= 10.0:
                    cgpa = val
                    break
            except ValueError:
                continue

    branches: list[str] = []
    for code, pat in _BRANCH_PATTERNS:
        if pat.search(text):
            branches.append(code)

    return {"cgpa": cgpa, "branches": branches}


def format_history_context(history: list[dict[str, Any]] | None, limit: int = 4) -> str:
    """Format recent conversation turns into a concise prompt block for routing/agents."""
    if not history:
        return ""
    lines: list[str] = []
    for msg in history[-limit:]:
        role = str(msg.get("role", "user")).strip().title()
        content = str(msg.get("content", "")).strip()
        if content:
            lines.append(f"{role}: {content[:350]}")
    return "\n".join(lines)
