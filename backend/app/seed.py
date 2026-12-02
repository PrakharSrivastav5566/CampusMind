"""CLI utility to create an administrator account and/or seed sample structured company records."""

import argparse
from sqlalchemy import select

from app.core.security import hash_password
from app.db.models import Company, CompanyRecruitmentInfo, User
from app.db.session import SessionLocal
from app.utils.text_parsers import slugify


def seed_admin(email: str, password: str, full_name: str) -> None:
    """Create or promote an administrator user from CLI arguments."""
    with SessionLocal() as db:
        normalized = email.strip().lower()
        user = db.execute(select(User).where(User.email == normalized)).scalar_one_or_none()
        if user is None:
            user = User(
                email=normalized,
                full_name=full_name,
                password_hash=hash_password(password),
                role="admin",
            )
            db.add(user)
            print(f"Created admin user: {normalized}")
        else:
            user.role = "admin"
            user.password_hash = hash_password(password)
            print(f"Updated existing user to admin: {normalized}")
        db.commit()


def seed_sample_companies() -> None:
    """Seed sample structured campus placement company entries (idempotent)."""
    samples = [
        {
            "name": "TCS",
            "industry": "IT Services & Consulting",
            "website": "https://www.tcs.com",
            "description": "Tata Consultancy Services campus recruitment drives (Ninja, Digital, Prime).",
            "roles": [
                {
                    "academic_year": "2026-27",
                    "job_role": "TCS Prime / Digital / Ninja",
                    "package_lpa": "3.36 - 9.0 LPA",
                    "eligibility_criteria": "60% or 6.0 CGPA throughout 10th, 12th, and Graduation; max 1 active backlog.",
                    "min_cgpa": 6.0,
                    "allowed_branches": ["CSE", "IT", "ECE", "EEE", "MCA"],
                    "selection_rounds": ["NQT Aptitude & Coding", "Technical Interview", "MR + HR Interview"],
                    "application_deadline": "2026-10-15",
                    "notes": "Strong DSA, SQL, and project fundamentals recommended for Digital/Prime.",
                }
            ],
        },
        {
            "name": "Infosys",
            "industry": "Technology Consulting & Digital Services",
            "website": "https://www.infosys.com",
            "description": "Infosys campus hiring for Systems Engineer and Specialist Programmer roles.",
            "roles": [
                {
                    "academic_year": "2026-27",
                    "job_role": "Specialist Programmer (SP)",
                    "package_lpa": "9.5 LPA",
                    "eligibility_criteria": "6.5+ CGPA with no active backlogs.",
                    "min_cgpa": 6.5,
                    "allowed_branches": ["CSE", "IT", "ECE"],
                    "selection_rounds": ["HackWithInfy / Online Coding", "Technical & HR Interview"],
                    "application_deadline": "2026-10-20",
                    "notes": "Focus on dynamic programming, graphs, and clean code.",
                }
            ],
        },
    ]

    with SessionLocal() as db:
        for item in samples:
            slug = slugify(item["name"])
            company = db.execute(select(Company).where(Company.slug == slug)).scalar_one_or_none()
            if company is None:
                company = Company(
                    name=item["name"],
                    slug=slug,
                    industry=item["industry"],
                    website=item["website"],
                    description=item["description"],
                )
                db.add(company)
                db.flush()
                for role in item["roles"]:
                    db.add(CompanyRecruitmentInfo(company_id=company.id, **role))
                print(f"Seeded company: {item['name']}")
        db.commit()


def main() -> None:
    parser = argparse.ArgumentParser(description="CampusMind database seed utility")
    parser.add_argument("--admin-email", help="Admin email to create/promote")
    parser.add_argument("--admin-password", help="Admin password")
    parser.add_argument("--admin-name", default="CampusMind Admin", help="Admin display name")
    parser.add_argument("--sample-companies", action="store_true", help="Seed sample company records")
    args = parser.parse_args()

    if args.admin_email and args.admin_password:
        seed_admin(args.admin_email, args.admin_password, args.admin_name)
    if args.sample_companies:
        seed_sample_companies()


if __name__ == "__main__":
    main()
