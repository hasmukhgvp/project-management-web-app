from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect

from accounts.rbac import get_active_view


class RoleWorkspaceMiddleware:
    """Attach active_view to request and immediately log out deactivated/locked users."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'user', None)
        if user and user.is_authenticated and (not user.is_active or getattr(user, 'account_locked', False)):
            logout(request)
            messages.error(request, 'Your account has been deactivated or locked. Please contact the administrator.')
            return redirect('accounts:login')
        request.active_view = get_active_view(request)
        return self.get_response(request)
