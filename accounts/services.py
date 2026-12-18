from __future__ import annotations

import hashlib
import re
import secrets
import urllib.parse
from datetime import timedelta

import bcrypt
import requests
from django.conf import settings
from django.contrib.auth.hashers import check_password
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import LoginLog, PasswordReset, Role, User

MAX_FAILED_ATTEMPTS = 5
RESET_TOKEN_TTL_MINUTES = 30
MIN_PASSWORD_LENGTH = 6

GOOGLE_AUTH_ENDPOINT = 'https://accounts.google.com/o/oauth2/v2/auth'
GOOGLE_TOKEN_ENDPOINT = 'https://oauth2.googleapis.com/token'
GOOGLE_USERINFO_ENDPOINT = 'https://www.googleapis.com/oauth2/v3/userinfo'

STUDENT_EMAIL_RE = re.compile(r'^(\d{9}|\d{12})(?:\.gvp)?@gujaratvidyapith\.org$', re.IGNORECASE)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')


def verify_password(password: str, password_hash: str) -> bool:
    if not password or not password_hash:
        return False
    if password_hash.startswith(('$2b$', '$2a$', '$2y$')):
        try:
            return bcrypt.checkpw(password.encode('utf-8'), password_hash.encode('utf-8'))
        except Exception:
            return False
    return check_password(password, password_hash)


def ensure_role(role_name: str) -> Role:
    role, _ = Role.objects.get_or_create(name=role_name)
    return role


def get_client_ip(request) -> str | None:
    if request is None:
        return None
    xff = request.META.get('HTTP_X_FORWARDED_FOR')
    if xff:
        return xff.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR')


def record_login(
    user: User | None,
    username: str,
    role: str | None,
    status: str,
    ip: str | None = None,
    browser: str | None = None,
    os_name: str | None = None,
) -> LoginLog:
    return LoginLog.objects.create(
        user=user,
        username=username,
        role=role,
        login_time=timezone.now(),
        ip_address=ip,
        browser=(browser or '')[:200] or None,
        os=(os_name or '')[:200] or None,
        status=status,
    )


def authenticate_user_credentials(
    username_or_email: str,
    password: str,
    role_name: str | None = None,
    ip: str | None = None,
    browser: str | None = None,
) -> User | None:
    identifier = (username_or_email or '').strip()
    if not identifier or not password:
        return None

    user = (
        User.objects.select_related('role', 'student_profile', 'faculty_profile')
        .filter(Q(username__iexact=identifier) | Q(email__iexact=identifier))
        .first()
    )
    if not user or not user.is_active:
        record_login(user, identifier, role_name, 'failed:invalid-credentials', ip, browser)
        return None
    if user.account_locked:
        record_login(user, identifier, role_name, 'failed:account-locked', ip, browser)
        return None

    if not verify_password(password, user.password):
        user.failed_attempts = (user.failed_attempts or 0) + 1
        status = 'failed:invalid-credentials'
        if user.failed_attempts >= MAX_FAILED_ATTEMPTS:
            user.account_locked = True
            status = 'failed:account-locked'
        user.save(update_fields=['failed_attempts', 'account_locked'])
        record_login(user, identifier, role_name, status, ip, browser)
        return None

    if role_name and (not user.role or user.role.name.lower() != role_name.lower()):
        record_login(user, identifier, role_name, 'failed:role-mismatch', ip, browser)
        return None

    user.failed_attempts = 0
    user.account_locked = False
    user.last_login = timezone.now()
    user.save(update_fields=['failed_attempts', 'account_locked', 'last_login'])
    record_login(user, user.username, user.role.name if user.role else None, 'success', ip, browser)
    return user


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def create_password_reset(user: User) -> tuple[PasswordReset, str]:
    PasswordReset.objects.filter(user=user, used=False).update(used=True)
    raw_token = secrets.token_urlsafe(48)
    now = timezone.now()
    pr = PasswordReset.objects.create(
        user=user,
        token=_hash_token(raw_token),
        created_at=now,
        expires_at=now + timedelta(minutes=RESET_TOKEN_TTL_MINUTES),
        used=False,
    )
    return pr, raw_token


def verify_password_reset(token: str) -> User | None:
    pr = PasswordReset.objects.select_related('user').filter(token=_hash_token(token), used=False).first()
    if not pr or pr.expires_at < timezone.now() or not pr.user.is_active:
        return None
    return pr.user


def consume_password_reset(token: str, new_password: str) -> tuple[bool, str]:
    if len(new_password or '') < MIN_PASSWORD_LENGTH:
        return False, f'Password must be at least {MIN_PASSWORD_LENGTH} characters long.'
    pr = PasswordReset.objects.select_related('user').filter(token=_hash_token(token), used=False).first()
    if not pr or pr.expires_at < timezone.now():
        return False, 'Reset link is invalid or expired.'
    user = pr.user
    if not user.is_active:
        return False, 'Your account has been deactivated. Please contact the administrator.'
    user.password = hash_password(new_password)
    user.failed_attempts = 0
    user.account_locked = False
    user.save(update_fields=['password', 'failed_attempts', 'account_locked'])
    pr.used = True
    pr.save(update_fields=['used'])
    return True, 'Password updated successfully.'


def send_password_reset_email(user: User, reset_url: str) -> None:
    subject = 'GV CS Project Portal — Password Reset'
    message = (
        f'Hello {user.full_name},\n\n'
        f'Use the link below within {RESET_TOKEN_TTL_MINUTES} minutes to reset your password:\n'
        f'{reset_url}\n'
    )
    send_mail(subject, message, settings.DEFAULT_FROM_EMAIL, [user.email], fail_silently=False)


def parse_enrollment_from_email(email: str) -> str | None:
    if not email:
        return None
    match = STUDENT_EMAIL_RE.match(email.strip())
    if match:
        return match.group(1)
    prefix = email.strip().split('@')[0].split('.gvp')[0]
    if re.match(r'^(\d{9}|\d{12})$', prefix):
        return prefix
    return None


def validate_student_email(email: str) -> str | None:
    if not email or '@' not in email:
        return 'Please enter a valid email address.'
    if not email.lower().endswith('@gujaratvidyapith.org'):
        return 'Only @gujaratvidyapith.org institutional emails are accepted for student registration.'
    if not parse_enrollment_from_email(email):
        return 'Your email must begin with a 9-digit or 12-digit enrollment number (e.g. 202301234@gujaratvidyapith.org).'
    return None


def _attach_or_create_student_profile(
    *,
    user: User,
    enrollment_no: str,
    full_name: str,
    email: str,
    program,
    semester: int,
) -> tuple[bool, str | None]:
    from projects.models import Program, Student

    program_code = program.code if isinstance(program, Program) else str(program or 'MCA')
    program_ref = program if isinstance(program, Program) else Program.objects.filter(code__iexact=program_code).first()

    existing = Student.objects.filter(enrollment_no=enrollment_no).first()
    if existing:
        if existing.user_id and existing.user_id != user.id:
            return False, f"Enrollment number '{enrollment_no}' is already linked to another account."
        existing.user = user
        existing.program = program_code
        existing.program_ref = program_ref
        if isinstance(program, Program) and program.department_id:
            existing.department = program.department
        existing.semester = semester
        if not existing.email:
            existing.email = email
        if not existing.name:
            existing.name = full_name
        existing.save(update_fields=['user', 'department', 'program', 'program_ref', 'semester', 'email', 'name'])
        return True, None

    Student.objects.create(
        user=user,
        enrollment_no=enrollment_no,
        name=full_name,
        email=email,
        department=program.department if isinstance(program, Program) else None,
        program=program_code,
        program_ref=program_ref,
        semester=semester,
    )
    return True, None


def _validate_program_and_semester(program_id: int, semester: int):
    from projects.models import Program

    program = Program.objects.filter(id=program_id, is_active=True).first()
    if not program:
        return None, 'Selected programme does not exist or is inactive. Please contact your administrator.'

    explicit_sems = list(program.semesters.filter(is_active=True).values_list('number', flat=True))
    if program.semesters.exists():
        if semester not in explicit_sems:
            return None, f'Selected semester is not open for {program.code}.'
    elif semester < 1 or semester > program.total_semesters:
        return None, f'Semester must be between 1 and {program.total_semesters} for {program.code}.'

    return program, None


def register_student(
    email: str,
    password: str,
    confirm_password: str,
    full_name: str,
    program_id: int,
    semester: int,
    ip: str | None = None,
) -> tuple[User | None, str | None]:
    from projects.models import Student

    email = (email or '').strip().lower()
    email_err = validate_student_email(email)
    if email_err:
        return None, email_err

    enrollment_no = parse_enrollment_from_email(email)
    if not enrollment_no:
        return None, 'Unable to determine enrollment number from your email address.'

    full_name = (full_name or '').strip()
    if not full_name:
        return None, 'Please enter your full name.'
    if not password or len(password) < MIN_PASSWORD_LENGTH:
        return None, f'Password must be at least {MIN_PASSWORD_LENGTH} characters long.'
    if password != confirm_password:
        return None, 'Passwords do not match. Please re-enter.'

    program, prog_err = _validate_program_and_semester(program_id, semester)
    if prog_err:
        return None, prog_err

    existing_by_email = User.objects.filter(email__iexact=email).first()
    if existing_by_email:
        if not existing_by_email.is_active:
            return None, 'Your account has been deactivated. Please contact the administrator.'
        return None, 'An account with this email address already exists. Please sign in instead.'

    existing_by_username = User.objects.filter(username=enrollment_no).first()
    if existing_by_username:
        if not existing_by_username.is_active:
            return None, 'Your account has been deactivated. Please contact the administrator.'
        return None, f"An account with enrollment number '{enrollment_no}' already exists. Please sign in instead."

    existing_stu = Student.objects.select_related('user').filter(enrollment_no=enrollment_no).first()
    if existing_stu and existing_stu.user_id is not None:
        return None, f"Enrollment number '{enrollment_no}' is already registered."

    with transaction.atomic():
        student_role = ensure_role('Student')
        user = User.objects.create(
            username=enrollment_no,
            full_name=full_name,
            email=email,
            password=hash_password(password),
            role=student_role,
            is_active=True,
            account_locked=False,
            last_login=timezone.now(),
        )
        ok, err = _attach_or_create_student_profile(
            user=user,
            enrollment_no=enrollment_no,
            full_name=full_name,
            email=email,
            program=program,
            semester=semester,
        )
        if not ok:
            raise ValueError(err or 'Failed to link student profile.')
        record_login(user, user.username, 'Student', 'success:local-registration', ip)
    return user, None


def is_google_auth_configured() -> bool:
    return bool(getattr(settings, 'GOOGLE_CLIENT_ID', '') and getattr(settings, 'GOOGLE_CLIENT_SECRET', ''))


def get_google_auth_url(state: str | None = None, redirect_uri: str | None = None) -> str:
    params = {
        'client_id': settings.GOOGLE_CLIENT_ID,
        'redirect_uri': redirect_uri or settings.GOOGLE_REDIRECT_URI,
        'response_type': 'code',
        'scope': 'openid email profile',
        'access_type': 'offline',
        'prompt': 'select_account',
    }
    hosted_domain = getattr(settings, 'GOOGLE_HOSTED_DOMAIN', '')
    if hosted_domain:
        params['hd'] = hosted_domain
    if state:
        params['state'] = state
    return f'{GOOGLE_AUTH_ENDPOINT}?{urllib.parse.urlencode(params)}'


def exchange_code_for_user_info(code: str, redirect_uri: str | None = None) -> tuple[dict | None, str | None]:
    if not is_google_auth_configured():
        return None, 'Google OAuth is not configured.'
    payload = {
        'client_id': settings.GOOGLE_CLIENT_ID,
        'client_secret': settings.GOOGLE_CLIENT_SECRET,
        'code': code,
        'grant_type': 'authorization_code',
        'redirect_uri': redirect_uri or settings.GOOGLE_REDIRECT_URI,
    }
    try:
        resp = requests.post(GOOGLE_TOKEN_ENDPOINT, data=payload, timeout=10)
        if resp.status_code != 200:
            try:
                err_data = resp.json()
                err_desc = err_data.get('error_description') or err_data.get('error') or resp.text
            except Exception:
                err_desc = resp.text
            return None, f'Google OAuth Error ({resp.status_code}): {err_desc}'
        token_data = resp.json()
        access_token = token_data.get('access_token')
        if not access_token:
            return None, 'Google returned a success response without an access token.'
        info_resp = requests.get(
            GOOGLE_USERINFO_ENDPOINT,
            headers={'Authorization': f'Bearer {access_token}'},
            timeout=10,
        )
        if info_resp.status_code != 200:
            return None, f'Failed to fetch Google profile info ({info_resp.status_code}).'
        return info_resp.json(), None
    except Exception as exc:
        return None, f'Connection error contacting Google OAuth: {exc}'


def authenticate_google_user(google_info: dict, ip: str | None = None) -> tuple[User | None, str | None]:
    email = (google_info.get('email') or '').strip()
    if not email:
        return None, 'Google account does not provide an email address.'

    hosted_domain = getattr(settings, 'GOOGLE_HOSTED_DOMAIN', '')
    if hosted_domain:
        required_suffix = f'@{hosted_domain.lower()}'
        if not email.lower().endswith(required_suffix):
            return None, f'Only @{hosted_domain} institutional accounts are permitted to sign in.'

    admin_emails = getattr(settings, 'GVP_ADMIN_EMAILS', ())
    if email.lower() in admin_emails:
        admin_role = ensure_role('Administrator')
        google_name = (google_info.get('name') or email.split('@')[0]).strip()
        user = User.objects.filter(Q(email__iexact=email) | Q(username__iexact=email)).first()
        if not user:
            user = User.objects.create(
                username=email,
                full_name=google_name or 'System Administrator',
                email=email.lower(),
                password=hash_password(secrets.token_urlsafe(16)),
                role=admin_role,
                is_active=True,
                is_staff=True,
                account_locked=False,
            )
        else:
            user.role = admin_role
            user.is_active = True
            user.is_staff = True
            user.account_locked = False
            if google_name and (not user.full_name or user.full_name == user.username):
                user.full_name = google_name
        user.failed_attempts = 0
        user.last_login = timezone.now()
        user.save()
        record_login(user, user.username, 'Administrator', 'success:google-oauth-admin', ip)
        return user, None

    user = User.objects.select_related('role', 'student_profile').filter(
        Q(email__iexact=email) | Q(username__iexact=email)
    ).first()
    if not user:
        enrollment_no = parse_enrollment_from_email(email)
        if enrollment_no or '.gvp@' in email.lower():
            return None, 'FIRST_TIME_STUDENT_SETUP'
        return None, 'FIRST_TIME_FACULTY_SETUP'

    role_name = user.role.name if user.role else None
    if not user.is_active:
        record_login(user, email, role_name, 'failed:account-inactive', ip)
        return None, 'Your account has been deactivated. Please contact the administrator.'
    if user.account_locked:
        record_login(user, email, role_name, 'failed:account-locked', ip)
        return None, 'Your account is locked due to too many failed attempts. Please contact the administrator.'
    if role_name == 'Student' and not hasattr(user, 'student_profile'):
        return None, 'NEEDS_STUDENT_PROFILE'

    google_name = (google_info.get('name') or '').strip()
    if google_name and (not user.full_name or user.full_name == user.username):
        user.full_name = google_name
    user.failed_attempts = 0
    user.last_login = timezone.now()
    user.save()
    record_login(user, user.username, role_name, 'success:google-oauth', ip)
    return user, None


def register_google_student(
    google_info: dict,
    program_id: int,
    semester: int,
    full_name: str | None = None,
    ip: str | None = None,
) -> tuple[User | None, str | None]:
    email = (google_info.get('email') or '').strip()
    if not email:
        return None, 'Google account does not provide an email address.'
    enrollment_no = parse_enrollment_from_email(email) or email.split('@')[0].split('.gvp')[0]
    if not enrollment_no:
        return None, 'Unable to determine enrollment number from email address.'
    program, prog_err = _validate_program_and_semester(program_id, semester)
    if prog_err:
        return None, prog_err

    student_role = ensure_role('Student')
    name = (full_name or google_info.get('name') or enrollment_no).strip()

    with transaction.atomic():
        user = User.objects.filter(Q(email__iexact=email) | Q(username__iexact=enrollment_no)).first()
        if not user:
            user = User.objects.create(
                username=enrollment_no,
                full_name=name,
                email=email.lower(),
                password=hash_password(secrets.token_urlsafe(16)),
                role=student_role,
                is_active=True,
            )
        else:
            if not user.is_active:
                return None, 'Your account has been deactivated. Please contact the administrator.'
            user.full_name = name
            user.role = student_role

        ok, err = _attach_or_create_student_profile(
            user=user,
            enrollment_no=enrollment_no,
            full_name=name,
            email=email.lower(),
            program=program,
            semester=semester,
        )
        if not ok:
            return None, err

        user.failed_attempts = 0
        user.account_locked = False
        user.last_login = timezone.now()
        user.save()
        record_login(user, user.username, 'Student', 'success:google-oauth-onboarding', ip)
    return user, None


def register_google_faculty(google_info: dict, ip: str | None = None) -> tuple[User | None, str | None]:
    from projects.models import Faculty

    email = (google_info.get('email') or '').strip()
    if not email:
        return None, 'Google account does not provide an email address.'
    if parse_enrollment_from_email(email) or '.gvp@' in email.lower():
        return None, 'Student emails must go through the student onboarding flow.'

    existing = User.objects.select_related('role').filter(email__iexact=email).first()
    if existing:
        if not existing.is_active:
            return None, 'Your account has been deactivated. Please contact the administrator.'
        existing.failed_attempts = 0
        existing.last_login = timezone.now()
        existing.save(update_fields=['failed_attempts', 'last_login'])
        record_login(existing, existing.username, existing.role.name if existing.role else None, 'success:google-oauth', ip)
        return existing, None

    faculty_role = ensure_role('Faculty')
    google_name = (google_info.get('name') or email.split('@')[0]).strip()
    with transaction.atomic():
        user = User.objects.create(
            username=email,
            full_name=google_name,
            email=email.lower(),
            password=hash_password(secrets.token_urlsafe(16)),
            role=faculty_role,
            is_active=True,
            last_login=timezone.now(),
        )
        faculty_profile = Faculty.objects.filter(email__iexact=email, user__isnull=True).first()
        if faculty_profile:
            faculty_profile.user = user
            faculty_profile.save(update_fields=['user'])
        record_login(user, user.username, 'Faculty', 'success:google-oauth-faculty-auto-register', ip)
    return user, None


@transaction.atomic
def change_user_password(
    user: User,
    current_password: str,
    new_password: str,
    confirm_password: str,
) -> tuple[bool, str]:
    if not verify_password(current_password, user.password):
        return False, 'Current password is incorrect.'
    if not new_password or len(new_password) < MIN_PASSWORD_LENGTH:
        return False, f'New password must be at least {MIN_PASSWORD_LENGTH} characters long.'
    if new_password != confirm_password:
        return False, 'New passwords do not match.'
    user.password = hash_password(new_password)
    user.save(update_fields=['password'])
    return True, 'Your password has been updated.'
