from __future__ import annotations

import secrets
from django.conf import settings
from django.db import transaction

LOGIN_ROLES = ['Administrator', 'Dean', 'HOD', 'Coordinator', 'Faculty', 'Student']

CORE_PERMISSIONS = {
    'admin.access': ('Access administrator workspace, departments, and user management', ['Administrator']),
    'coordinator.access': ('Manage programmes, faculties, students, and allocations', ['Administrator', 'Dean', 'HOD', 'Coordinator']),
    'faculty.access': ('Access faculty project guidance workspace', ['Administrator', 'Dean', 'HOD', 'Coordinator', 'Faculty']),
    'student.access': ('Access student project workspace', ['Administrator', 'Student']),
}


@transaction.atomic
def bootstrap_roles_and_admins() -> list[str]:
    """
    Idempotently create RBAC roles, permissions, and Administrator accounts from .env.
    Creates no dummy academic/student/faculty data.
    """
    from accounts.models import Permission, Role, RolePermission, User
    from accounts.services import hash_password

    logs: list[str] = []
    roles = {name: Role.objects.get_or_create(name=name)[0] for name in LOGIN_ROLES}

    for code, (description, role_names) in CORE_PERMISSIONS.items():
        perm, created = Permission.objects.get_or_create(code=code, defaults={'description': description})
        if not created and perm.description != description:
            perm.description = description
            perm.save(update_fields=['description'])
        for rname in role_names:
            RolePermission.objects.get_or_create(role=roles[rname], permission=perm)

    logs.append(f'RBAC roles & permissions synced: {", ".join(LOGIN_ROLES)}')

    admin_role = roles['Administrator']
    admin_emails = list(getattr(settings, 'GVP_ADMIN_EMAILS', ()))
    admin_pw = (getattr(settings, 'GVP_ADMIN_PASSWORD', '') or '').strip()

    if not admin_emails:
        logs.append('Notice: No ADMIN_EMAILS configured in .env; skipped admin account creation.')
        return logs

    if not admin_pw:
        admin_pw = secrets.token_urlsafe(16)
        logs.append('Warning: ADMIN_PASSWORD is not set in .env; used a generated fallback password.')

    for email in admin_emails:
        user = User.objects.filter(email__iexact=email).first()
        if not user:
            User.objects.create(
                username=email,
                full_name=f"Admin ({email.split('@')[0]})",
                email=email.lower(),
                password=hash_password(admin_pw),
                role=admin_role,
                is_active=True,
                is_staff=True,
                is_superuser=True,
                account_locked=False,
                failed_attempts=0,
            )
            logs.append(f'Administrator account provisioned from .env: {email}')
        else:
            user.role = admin_role
            user.is_active = True
            user.is_staff = True
            user.is_superuser = True
            user.account_locked = False
            user.failed_attempts = 0
            user.password = hash_password(admin_pw)
            user.save()
            logs.append(f'Administrator account synced from .env: {email}')

    return logs
