"""Shared deterministic company identification and alias matching utilities."""

from collections.abc import Sequence
import re
from typing import TypeVar

from app.db.models import Company

TCompany = TypeVar("TCompany", bound=Company)

_CORPORATE_STOPWORDS = {
    "ltd",
    "limited",
    "pvt",
    "private",
    "inc",
    "corp",
    "corporation",
    "co",
    "company",
    "india",
    "p",
    "llp",
    "llc",
    "plc",
    "technologies",
    "technology",
    "solutions",
    "solution",
    "consulting",
    "systems",
    "system",
    "services",
    "service",
    "centre",
    "center",
    "campus",
    "innovation",
}

# Single words that are too generic or collide with platform terminology (e.g. "Gemini Flash").
_AMBIGUOUS_SINGLE_ALIASES = {
    "gemini",
    "tata",
    "one",
    "campus",
    "digital",
    "online",
    "global",
    "tech",
}

_STRIP_QUOTES = "`'\"“”‘’~*•:;,. "


def _clean_extracted_company(raw: str) -> str:
    cleaned = re.sub(r"\s+", " ", raw).strip(_STRIP_QUOTES)
    # Fix OCR dropping closing parenthesis inside "... (P) Ltd."
    if "(P" in cleaned and "(P)" not in cleaned:
        cleaned = cleaned.replace("(P", "(P)")
    return cleaned.strip(" -")


def extract_company_name_from_pdf_text(text: str) -> str | None:
    """
    Identify company name deterministically from extracted PDF notice/brochure text.
    Never inspects filenames.
    """
    if not text:
        return None

    head = text[:2500]

    # Pattern 1: "... of `Company Name` is scheduled" or OCR-quoted variant
    body_match = re.search(
        r"(?:Campus Recruitment|Internship|Digital Recruitment|Online Campus Recruitment|"
        r"Pool Recruitment(?:\s*-\s*[A-Za-z0-9\s]+)?)\s+of\s+([^\n]{2,100}?)\s+is\s+scheduled",
        head,
        flags=re.IGNORECASE,
    )
    if body_match:
        candidate = _clean_extracted_company(body_match.group(1))
        if len(candidate) >= 2:
            return candidate

    # Pattern 2: Email subject header "Register Yourself ( ... @ Company Name )"
    for line in head.splitlines()[:25]:
        subj_match = re.search(
            r"(?:Campus Recruitment|Internship|Digital Recruitment|Online Campus Recruitment|"
            r"Pool Recruitment[^@]*)\s*@\s*(.+?)\)\s*$",
            line.strip(),
            flags=re.IGNORECASE,
        )
        if subj_match:
            candidate = _clean_extracted_company(subj_match.group(1))
            if len(candidate) >= 2:
                return candidate

    # Pattern 3: Generic fallback "<Company Name> Placement Brochure / Campus Recruitment"
    generic_match = re.search(
        r"(?:Recruitment\s+(?:at|@|for)|Welcome\s+to)\s+([A-Z][A-Za-z0-9&.,()\s-]{2,70})",
        head,
    )
    if generic_match:
        candidate = _clean_extracted_company(generic_match.group(1))
        if len(candidate) >= 2:
            return candidate

    return None


def company_name_aliases(name: str, slug: str = "") -> list[str]:
    """Build normalized match aliases for a company name (ordered longest-first)."""
    aliases: set[str] = set()
    normalized_full = re.sub(r"\s+", " ", name.lower()).strip()
    if normalized_full:
        aliases.add(normalized_full)
    if slug:
        aliases.add(slug.lower())

    tokens = [t for t in re.findall(r"[a-z0-9]+", name.lower()) if t]
    core_tokens = [t for t in tokens if t not in _CORPORATE_STOPWORDS]

    if len(core_tokens) >= 2:
        aliases.add(" ".join(core_tokens))
    if core_tokens:
        first_core = core_tokens[0]
        if len(first_core) >= 3 and first_core not in _AMBIGUOUS_SINGLE_ALIASES:
            aliases.add(first_core)
    elif tokens:
        if len(tokens[0]) >= 3 and tokens[0] not in _AMBIGUOUS_SINGLE_ALIASES:
            aliases.add(tokens[0])

    # Specific plural flexibility e.g. "Gemini Solution Pvt. Ltd." -> "gemini solutions"
    if "gemini solution" in normalized_full:
        aliases.add("gemini solutions")
        aliases.add("gemini solution")

    return sorted(aliases, key=len, reverse=True)


def match_company_in_text(companies: Sequence[TCompany], text: str) -> TCompany | None:
    """Match a DB Company record from a student query or extracted name via word boundaries."""
    lower = re.sub(r"\s+", " ", (text or "").lower()).strip()
    if not lower:
        return None

    best_company: TCompany | None = None
    best_len = 0
    for company in companies:
        for alias in company_name_aliases(company.name, getattr(company, "slug", "")):
            pattern = rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])"
            if re.search(pattern, lower) and len(alias) > best_len:
                best_company = company
                best_len = len(alias)
    return best_company


def extract_unlisted_company_candidate(query: str) -> str | None:
    """
    Extract an explicitly named company when no KB company matched.

    Works case-insensitively on both preposition-anchored phrasings
    ('Tell me about Google', 'hiring at amazon', 'package of stripe') and
    subject-before-keyword phrasings ("What is Google's package?",
    'Amazon selection rounds', 'Does Netflix hire freshers?').

    Returns None for generic placement queries without a specific company
    ('How should I prepare for coding rounds?', 'What are common selection rounds?').
    """
    _GENERIC_WORDS = {
        # Grammar / question / pronouns / verbs
        "i", "me", "my", "we", "our", "you", "your", "they", "their", "it", "its",
        "he", "she", "this", "that", "these", "those", "the", "a", "an",
        "all", "any", "some", "each", "every", "many", "most", "much", "few",
        "several", "both", "other", "another", "same", "such",
        "what", "which", "who", "whom", "whose", "when", "where", "why", "how",
        "is", "are", "was", "were", "be", "been", "being", "am",
        "has", "have", "had", "do", "does", "did",
        "can", "could", "would", "should", "will", "shall", "may", "might", "must",
        "tell", "explain", "describe", "give", "show", "get", "find", "list",
        "check", "know", "learn", "understand", "compare", "prepare", "preparing",
        "crack", "clear", "pass", "ace", "sit", "apply", "join", "visit", "visits",
        "hire", "hires", "offer", "offers", "recruit", "recruits", "ask", "asked",
        "and", "or", "but", "nor", "not", "no", "yes", "if", "then", "than", "as",
        "of", "in", "on", "at", "to", "for", "with", "from", "by", "about",
        "regarding", "between", "among", "across", "during", "before", "after",
        "under", "above", "into", "onto", "per", "via", "vs", "versus",
        # Placement / recruitment terms
        "campus", "campusmind", "placement", "placements", "drive", "drives",
        "recruitment", "recruiting", "hiring", "selection", "process",
        "round", "rounds", "stage", "stages", "step", "steps",
        "interview", "interviews", "mock", "practice", "prep", "preparation",
        "brochure", "brochures", "circular", "circulars", "notice", "notices",
        "company", "companies", "organization", "organizations", "firm", "firms",
        "employer", "employers", "industry", "industries", "sector", "sectors",
        "package", "packages", "ctc", "lpa", "salary", "salaries", "compensation",
        "stipend", "pay", "job", "jobs", "role", "roles", "position", "positions",
        "opening", "openings", "profile", "profiles", "jd",
        "eligibility", "eligible", "criteria", "cutoff", "cutoffs", "cgpa", "gpa",
        "percentage", "marks", "score", "scores", "backlog", "backlogs",
        "deadline", "deadlines", "date", "dates", "schedule", "scheduled",
        "syllabus", "pattern", "format", "tips", "strategy", "strategies",
        "advice", "guidance", "question", "questions", "answer", "answers",
        "feedback", "evaluation", "report", "reports", "resume", "cv",
        "document", "documents", "pdf", "pdfs", "detail", "details",
        "info", "information", "summary", "overview",
        # CS / interview topics / domain nouns
        "technical", "hr", "aptitude", "reasoning", "logical", "verbal",
        "quantitative", "quant", "coding", "programming", "dsa",
        "algorithm", "algorithms", "data", "structure", "structures",
        "system", "design", "lld", "hld", "oop", "oops", "dbms", "sql", "nosql",
        "os", "operating", "network", "networking", "networks", "cn",
        "cloud", "devops", "web", "backend", "frontend", "fullstack", "full", "stack",
        "mobile", "android", "ios", "ml", "ai", "machine", "learning", "deep",
        "analytics", "testing", "qa", "security", "cybersecurity",
        "behavioral", "behavioural", "situational", "managerial",
        "gd", "group", "discussion", "case", "study",
        "online", "assessment", "oa", "test", "tests", "exam", "exams",
        "written", "mcq", "mcqs", "voice", "audio",
        "project", "projects", "skill", "skills", "experience",
        "internship", "internships", "intern", "interns",
        # Candidates / degrees / branches / qualifiers
        "student", "students", "fresher", "freshers", "graduate", "graduates",
        "candidate", "candidates", "applicant", "applicants", "beginner", "beginners",
        "engineer", "engineers", "engineering", "developer", "developers",
        "sde", "swe", "analyst", "analysts", "consultant", "associate", "associates",
        "trainee", "trainees", "branch", "branches", "degree", "degrees",
        "btech", "b.tech", "be", "mtech", "m.tech", "mca", "bca", "bsc", "msc", "mba",
        "cse", "it", "ece", "eee", "mech", "mechanical", "civil", "cs",
        "computer", "science", "electronics", "communication", "electrical",
        "batch", "year", "college", "university",
        "common", "general", "typical", "standard", "average", "minimum", "min",
        "max", "maximum", "highest", "lowest", "required", "necessary", "essential",
        "important", "basic", "advanced", "good", "best", "top", "major", "leading",
        "upcoming", "current", "new", "different", "various", "overall", "specific",
        "related", "product", "service", "based", "startup", "startups",
        "mnc", "mncs", "fintech", "edtech", "off", "off-campus", "on-campus", "pool",
        "first", "second", "third", "final", "last", "next", "previous",
    }

    _STANDALONE_CORPORATE_SUFFIXES = {
        "consultancy", "services", "service", "technologies", "technology",
        "solutions", "solution", "systems", "system", "labs", "lab",
        "corp", "corporation", "inc", "ltd", "limited", "pvt", "private",
        "india", "global", "digital", "group", "campus", "software",
    }

    def _is_numeric_token(tok: str) -> bool:
        return bool(re.fullmatch(r"[\d.,+-]+", tok))

    def _format_candidate(raw_tokens: list[str]) -> str | None:
        while raw_tokens and raw_tokens[-1] == "&":
            raw_tokens.pop()
        while raw_tokens and raw_tokens[0] == "&":
            raw_tokens.pop(0)
        if not raw_tokens:
            return None
        # Reject single-token generic corporate words (e.g. "Services", "Solutions")
        if len(raw_tokens) == 1 and raw_tokens[0].lower() in _STANDALONE_CORPORATE_SUFFIXES:
            return None
        formatted = [
            tok if any(ch.isupper() for ch in tok) else tok.title()
            for tok in raw_tokens
        ]
        return " ".join(formatted)

    cleaned = re.sub(r"\s+", " ", query.strip()).replace("’", "'")
    cleaned = re.sub(r"'s\b", "", cleaned, flags=re.IGNORECASE)
    token_re = re.compile(r"[A-Za-z0-9&]+(?:[.-][A-Za-z0-9&]+)*")

    # Pass 1: Preposition-anchored company mentions ("about Google", "at amazon", "of Stripe")
    anchor_pattern = re.compile(r"\b(?:for|at|with|about|regarding|of)\s+", re.IGNORECASE)
    for m in anchor_pattern.finditer(cleaned):
        tail = cleaned[m.end():]
        tokens = token_re.findall(tail)
        company_tokens: list[str] = []
        for tok in tokens:
            low = tok.lower()
            if low in _GENERIC_WORDS or _is_numeric_token(low) or (low == "&" and not company_tokens):
                break
            company_tokens.append(tok)
            if len(company_tokens) == 4:
                break
        candidate = _format_candidate(company_tokens)
        if candidate:
            return candidate

    # Pass 2: Subject-before-keyword phrasings ("Google selection rounds", "What is Amazon package?", "Does Netflix hire...")
    subject_pattern = re.compile(
        r"\b(?:"
        r"selection\s+rounds?|hiring\s+process|recruitment\s+process|interview\s+process|"
        r"(?:technical|hr|mock)\s+interview|campus\s+drive|placement\s+(?:process|drive|details|brochure)|"
        r"package|ctc|lpa|salary|eligibility|cgpa|cutoff|brochure|job\s+roles?|hiring|"
        r"hire|hires|visit|visits"
        r")\b",
        re.IGNORECASE,
    )
    for m in subject_pattern.finditer(cleaned):
        prefix = cleaned[:m.start()]
        tokens = token_re.findall(prefix)
        reversed_tokens: list[str] = []
        for tok in reversed(tokens):
            low = tok.lower()
            if low in _GENERIC_WORDS or _is_numeric_token(low):
                break
            reversed_tokens.append(tok)
            if len(reversed_tokens) == 4:
                break
        reversed_tokens.reverse()
        candidate = _format_candidate(reversed_tokens)
        if candidate:
            return candidate

    return None
