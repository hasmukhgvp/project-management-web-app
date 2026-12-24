from django.conf import settings

from accounts.rbac import get_active_view


def gvp_context(request):
    user = getattr(request, 'user', None)
    role_name = ''
    if user and user.is_authenticated:
        if getattr(user, 'role', None):
            role_name = user.role.name
        elif getattr(user, 'is_superuser', False):
            role_name = 'Administrator'
    active_view = get_active_view(request) if (user and user.is_authenticated) else ''
    return {
        'gvp_role': role_name,
        'gvp_active_view': active_view,
        'gvp_department': getattr(user, 'department', None) if (user and user.is_authenticated) else None,
        'gvp_has_faculty_profile': bool(user and user.is_authenticated and getattr(user, 'faculty_profile', None)),
        'enable_student_registration': getattr(settings, 'ENABLE_STUDENT_REGISTRATION', False),
        'enable_google_login': getattr(settings, 'ENABLE_GOOGLE_LOGIN', False),
    }
