from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import redirect

DEFAULT_ROLE_PERMISSIONS: dict[str, set[str]] = {
    'Administrator': {'admin.access', 'coordinator.access', 'faculty.access', 'student.access'},
    'Dean': {'coordinator.access', 'faculty.access'},
    'HOD': {'coordinator.access', 'faculty.access'},
    'Coordinator': {'coordinator.access', 'faculty.access'},
    'Faculty': {'faculty.access'},
    'Student': {'student.access'},
}

DEPARTMENT_SCOPED_ROLES = {'HOD', 'Coordinator'}


def is_department_scoped(user) -> bool:
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    if getattr(user, 'is_superuser', False):
        return False
    role_name = user.role.name if getattr(user, 'role', None) else ''
    return role_name in DEPARTMENT_SCOPED_ROLES


def has_permission(user, permission_code: str) -> bool:
    if not user or not getattr(user, 'is_authenticated', False):
        return False
    if getattr(user, 'is_superuser', False):
        return True
    role = getattr(user, 'role', None)
    if not role:
        return False
    if role.name == 'Administrator':
        return True
    if permission_code in DEFAULT_ROLE_PERMISSIONS.get(role.name, set()):
        return True
    return role.role_permissions.filter(permission__code=permission_code).exists()


def get_active_view(request) -> str:
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        return ''
    role = getattr(user, 'role', None)
    if not role:
        return 'Administrator' if getattr(user, 'is_superuser', False) else ''
    role_name = role.name
    if role_name == 'Administrator':
        view = request.session.get('active_view', 'Administrator')
        return view if view in ('Administrator', 'Faculty') else 'Administrator'
    if role_name == 'HOD' and hasattr(user, 'faculty_profile'):
        view = request.session.get('active_view', 'HOD')
        return view if view in ('HOD', 'Faculty') else 'HOD'
    if role_name == 'Dean' and hasattr(user, 'faculty_profile'):
        view = request.session.get('active_view', 'Dean')
        return view if view in ('Dean', 'Faculty') else 'Dean'
    return role_name


def role_required(*allowed_roles: str):
    """Decorator checking user.role.name (or superuser)."""
    def decorator(view_func):
        @login_required
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if getattr(request.user, 'is_superuser', False):
                return view_func(request, *args, **kwargs)
            role_name = request.user.role.name if getattr(request.user, 'role', None) else ''
            if role_name in allowed_roles:
                return view_func(request, *args, **kwargs)
            messages.error(request, 'You do not have permission to access this page.')
            return HttpResponseForbidden('You do not have permission to access this page.')
        return _wrapped
    return decorator


def permission_required(permission_code: str):
    """Decorator checking RBAC permission code."""
    def decorator(view_func):
        @login_required
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if has_permission(request.user, permission_code):
                return view_func(request, *args, **kwargs)
            messages.error(request, 'You do not have permission to access this workspace.')
            return redirect('projects:dashboard')
        return _wrapped
    return decorator
