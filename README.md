# Project Allocation System — Gujarat Vidyapith

A multi-department Django web application for managing academic departments, programmes, faculty specializations, student projects, and fair specialization-aware random faculty–student allocation.

## Features
- **Environment-Driven Bootstrap (`.env`)**:
  - Zero dummy data. On `migrate` (or `python manage.py bootstrap_accounts`), RBAC roles, permissions, and Administrator account(s) are provisioned automatically from `.env` (`ADMIN_EMAILS`, `ADMIN_PASSWORD`).
- **Multi-Department Management**:
  - Admin/Coordinator manages **Departments**, **Programmes & Semesters**, **Technologies/Subjects** (with aliases/synonyms and typo tolerance), **Faculties**, and **Students**.
  - Run balanced allocations per department or across all departments.
- **Gujarat Vidyapith Auth & RBAC (`accounts`)**:
  - Custom `accounts.User` with `Role` (`Administrator`, `Coordinator`, `Faculty`, `Student`), bcrypt password hashing (`GVPAuthBackend`), login via email/username/enrollment, 5-attempt lockout, `LoginLog`, password reset, institutional `@gujaratvidyapith.org` student registration (dynamically showing admin-configured Departments, Programmes, and Semesters), and optional Google OAuth 2.0.
- **Balanced Random & Specialization-Aware Allocation**:
  - Strict equal balance across active faculties ($\lfloor N/F \rfloor$ to $\lceil N/F \rceil$ students per faculty).
  - Matches student project technologies with faculty specializations within fair capacity; distributes undefined-subject or overflow students evenly via random fallback while preserving locked assignments.
- **Excel & CSV Import/Export & Printable Reports**:
  - Import and export both Excel (`.xlsx`) and CSV files, plus print-ready department allocation reports.

## Setup & Running Locally

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env   # Edit ADMIN_EMAILS and ADMIN_PASSWORD
python manage.py migrate
python manage.py runserver
```

- Portal URL: `http://127.0.0.1:8000/`
- Sign in with the `ADMIN_EMAILS` / `ADMIN_PASSWORD` configured in `.env`.
- If you ever delete `db.sqlite3`, running `python manage.py migrate` automatically re-creates the RBAC roles and `.env` admin account.

## Running Tests

```bash
.venv/bin/python manage.py test -v 2
```
