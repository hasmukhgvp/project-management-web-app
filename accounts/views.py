from __future__ import annotations

import secrets

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login as auth_login, logout as auth_logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.core.mail import EmailMultiAlternatives
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from accounts.forms import PortalUserForm
from accounts.models import Role, User
from accounts.rbac import permission_required
from accounts.services import (
    authenticate_google_user,
    authenticate_user_credentials,
    change_user_password,
    consume_password_reset,
    create_password_reset,
    exchange_code_for_user_info,
    get_client_ip,
    get_google_auth_url,
    is_google_auth_configured,
    parse_enrollment_from_email,
    register_google_faculty,
    register_google_student,
    register_student,
    send_password_reset_email,
    verify_password_reset,
)


def _google_redirect_uri(request) -> str:
    configured = getattr(settings, 'GOOGLE_REDIRECT_URI', '')
    if configured:
        return configured
    return request.build_absolute_uri(reverse('accounts:google_callback'))


@require_http_methods(['GET', 'POST'])
def login_view(request):
    if request.user.is_authenticated:
        return redirect('projects:dashboard')

    if request.method == 'POST':
        identifier = request.POST.get('username', '').strip()
        password = request.POST.get('password', '')
        if not identifier or not password:
            messages.error(request, 'Please enter both your username/email and password.')
        else:
            user = authenticate_user_credentials(
                identifier,
                password,
                ip=get_client_ip(request),
                browser=request.META.get('HTTP_USER_AGENT'),
            )
            if user is None:
                messages.error(
                    request,
                    'Invalid credentials or your account has been locked. Please check your username/password and try again.',
                )
            else:
                auth_login(request, user, backend='accounts.backends.GVPAuthBackend')
                return redirect(request.GET.get('next') or 'projects:dashboard')

    google_url = ''
    if getattr(settings, 'ENABLE_GOOGLE_LOGIN', False) and is_google_auth_configured():
        state = secrets.token_urlsafe(24)
        request.session['google_oauth_state'] = state
        google_url = get_google_auth_url(state=state, redirect_uri=_google_redirect_uri(request))

    return render(request, 'accounts/login.html', {'google_url': google_url})


@require_POST
def logout_view(request):
    auth_logout(request)
    return redirect('accounts:login')


@login_required
@require_POST
def switch_view_mode(request):
    role_name = request.user.role.name if getattr(request.user, 'role', None) else ''
    if role_name == 'Administrator':
        target = request.POST.get('active_view', 'Administrator')
        if target in ('Administrator', 'Faculty'):
            request.session['active_view'] = target
    elif role_name == 'HOD' and hasattr(request.user, 'faculty_profile'):
        target = request.POST.get('active_view', 'HOD')
        if target in ('HOD', 'Faculty'):
            request.session['active_view'] = target
    elif role_name == 'Dean' and hasattr(request.user, 'faculty_profile'):
        target = request.POST.get('active_view', 'Dean')
        if target in ('Dean', 'Faculty'):
            request.session['active_view'] = target
    return redirect('projects:dashboard')


def _semesters_for_program(program) -> list[dict]:
    """Return active semester choices for a programme, falling back to 1..total_semesters."""
    if program.semesters.exists():
        return [
            {'number': s.number, 'label': s.display_name}
            for s in program.semesters.filter(is_active=True).order_by('number')
        ]
    return [
        {'number': n, 'label': f'Semester {n}'}
        for n in range(1, program.total_semesters + 1)
    ]


def _program_options_context(
    selected_department_id: int | None,
    selected_program_id: int | None,
    selected_semester: int | None,
):
    from projects.models import Department, Program

    departments = list(Department.objects.filter(is_active=True).order_by('code'))
    all_programs = list(
        Program.objects.filter(is_active=True)
        .select_related('department')
        .prefetch_related('semesters')
        .order_by('code')
    )

    if not selected_department_id and departments:
        selected_department_id = departments[0].id

    dept_programs_map: dict[str, list[dict]] = {}
    for dept in departments:
        dept_programs_map[str(dept.id)] = [
            {'id': p.id, 'label': f'{p.code} · {p.name}'}
            for p in all_programs
            if p.department_id == dept.id or p.department_id is None
        ]

    if selected_department_id:
        programs = [
            p for p in all_programs
            if p.department_id == selected_department_id or p.department_id is None
        ]
    else:
        programs = all_programs

    semesters_map = {str(p.id): _semesters_for_program(p) for p in all_programs}

    valid_prog_ids = {p.id for p in programs}
    if (not selected_program_id or selected_program_id not in valid_prog_ids) and programs:
        selected_program_id = programs[0].id
    current_semesters = semesters_map.get(str(selected_program_id), []) if selected_program_id else []
    valid_sem_nums = {s['number'] for s in current_semesters}
    if (not selected_semester or selected_semester not in valid_sem_nums) and current_semesters:
        selected_semester = current_semesters[0]['number']

    return {
        'departments': departments,
        'programs': programs,
        'semesters': current_semesters,
        'dept_programs_map': dept_programs_map,
        'program_semesters_map': semesters_map,
        'selected_department_id': selected_department_id,
        'selected_program_id': selected_program_id,
        'selected_semester': selected_semester,
    }


def _parse_int(val):
    try:
        return int(val) if val else None
    except ValueError:
        return None


@require_http_methods(['GET', 'POST'])
def student_register_view(request):
    if request.user.is_authenticated:
        return redirect('projects:dashboard')
    if not getattr(settings, 'ENABLE_STUDENT_REGISTRATION', False):
        messages.info(request, 'Student self-registration is disabled. Students are added by the administrator.')
        return redirect('accounts:login')

    selected_department_id = _parse_int(request.POST.get('department_id'))
    selected_program_id = _parse_int(request.POST.get('program_id'))
    selected_semester = _parse_int(request.POST.get('semester'))

    prog_ctx = _program_options_context(selected_department_id, selected_program_id, selected_semester)
    form_data = {
        'email': request.POST.get('email', ''),
        'full_name': request.POST.get('full_name', ''),
        'department_id': prog_ctx['selected_department_id'],
        'program_id': prog_ctx['selected_program_id'],
        'semester': prog_ctx['selected_semester'],
    }

    if request.method == 'POST':
        user, err = register_student(
            email=form_data['email'],
            password=request.POST.get('password', ''),
            confirm_password=request.POST.get('confirm_password', ''),
            full_name=form_data['full_name'],
            program_id=form_data['program_id'] or 0,
            semester=form_data['semester'] or 0,
            ip=get_client_ip(request),
        )
        if err:
            messages.error(request, err)
        else:
            auth_login(request, user, backend='accounts.backends.GVPAuthBackend')
            messages.success(request, 'Account created! Welcome to the GV Project Allocation Portal.')
            return redirect('projects:dashboard')

    return render(
        request,
        'accounts/register.html',
        {
            **prog_ctx,
            'form_data': form_data,
        },
    )


def google_callback_view(request):
    if not getattr(settings, 'ENABLE_GOOGLE_LOGIN', False):
        messages.error(request, 'Google Sign-In is disabled on this deployment.')
        return redirect('accounts:login')

    err_param = request.GET.get('error')
    if err_param:
        messages.error(request, f"Google Sign-In failed: {request.GET.get('error_description') or err_param}")
        return redirect('accounts:login')

    code = request.GET.get('code')
    if not code:
        messages.error(request, 'Missing Google authorization code.')
        return redirect('accounts:login')

    expected_state = request.session.pop('google_oauth_state', None)
    got_state = request.GET.get('state')
    if expected_state and got_state != expected_state:
        messages.error(request, 'Invalid OAuth state. Please try signing in again.')
        return redirect('accounts:login')

    google_info, exchange_err = exchange_code_for_user_info(code, redirect_uri=_google_redirect_uri(request))
    if not google_info:
        messages.error(request, exchange_err or 'Failed to authenticate with Google.')
        return redirect('accounts:login')

    ip = get_client_ip(request)
    oauth_user, oauth_err = authenticate_google_user(google_info, ip=ip)
    if oauth_user:
        auth_login(request, oauth_user, backend='accounts.backends.GVPAuthBackend')
        return redirect('projects:dashboard')

    if oauth_err in ('FIRST_TIME_STUDENT_SETUP', 'NEEDS_STUDENT_PROFILE'):
        if not getattr(settings, 'ENABLE_STUDENT_REGISTRATION', False):
            messages.info(request, 'Student self-registration is disabled. Please contact your administrator.')
            return redirect('accounts:login')
        request.session['google_pending_registration'] = google_info
        return redirect('accounts:google_onboarding')

    if oauth_err == 'FIRST_TIME_FACULTY_SETUP':
        faculty_user, reg_err = register_google_faculty(google_info, ip=ip)
        if faculty_user:
            auth_login(request, faculty_user, backend='accounts.backends.GVPAuthBackend')
            return redirect('projects:dashboard')
        messages.error(request, reg_err or 'Faculty account creation failed.')
        return redirect('accounts:login')

    messages.error(request, oauth_err or 'Google authentication failed.')
    return redirect('accounts:login')


@require_http_methods(['GET', 'POST'])
def google_onboarding_view(request):
    if not getattr(settings, 'ENABLE_STUDENT_REGISTRATION', False):
        messages.info(request, 'Student self-registration is disabled. Please contact your administrator.')
        return redirect('accounts:login')
    google_info = request.session.get('google_pending_registration')
    if not google_info:
        return redirect('accounts:login')

    email = (google_info.get('email') or '').strip()
    enrollment_no = parse_enrollment_from_email(email) or email.split('@')[0].split('.gvp')[0]

    selected_department_id = _parse_int(request.POST.get('department_id'))
    selected_program_id = _parse_int(request.POST.get('program_id'))
    selected_semester = _parse_int(request.POST.get('semester'))

    prog_ctx = _program_options_context(selected_department_id, selected_program_id, selected_semester)

    if request.method == 'POST':
        if 'cancel' in request.POST:
            request.session.pop('google_pending_registration', None)
            return redirect('accounts:login')
        full_name = request.POST.get('full_name', '').strip()
        program_id = int(request.POST.get('program_id') or 0)
        semester = int(request.POST.get('semester') or 0)
        if not full_name:
            messages.error(request, 'Please enter your full name.')
        else:
            user, err = register_google_student(
                google_info=google_info,
                program_id=program_id,
                semester=semester,
                full_name=full_name,
                ip=get_client_ip(request),
            )
            if err:
                messages.error(request, err)
            else:
                request.session.pop('google_pending_registration', None)
                auth_login(request, user, backend='accounts.backends.GVPAuthBackend')
                messages.success(request, 'Profile setup complete!')
                return redirect('projects:dashboard')

    return render(
        request,
        'accounts/onboarding.html',
        {
            'email': email,
            'enrollment_no': enrollment_no,
            'default_name': (google_info.get('name') or enrollment_no).strip(),
            **prog_ctx,
        },
    )


@require_http_methods(['GET', 'POST'])
def password_reset_request_view(request):
    if request.method == 'POST':
        email = request.POST.get('email', '').strip().lower()
        user = User.objects.filter(email__iexact=email, is_active=True).first()
        if user:
            _, raw_token = create_password_reset(user)
            reset_url = request.build_absolute_uri(reverse('accounts:password_reset_confirm', args=[raw_token]))
            try:
                send_password_reset_email(user, reset_url)
            except Exception:
                pass
        messages.success(request, 'If an account with that email exists, a password reset link has been sent.')
        return redirect('accounts:login')
    return render(request, 'accounts/password_reset_request.html')


@require_http_methods(['GET', 'POST'])
def password_reset_confirm_view(request, token: str):
    user = verify_password_reset(token)
    if not user:
        messages.error(request, 'This password reset link is invalid or has expired.')
        return redirect('accounts:login')
    if request.method == 'POST':
        pw1 = request.POST.get('password', '')
        pw2 = request.POST.get('confirm_password', '')
        if pw1 != pw2:
            messages.error(request, 'Passwords do not match.')
        else:
            ok, msg = consume_password_reset(token, pw1)
            if ok:
                messages.success(request, msg)
                return redirect('accounts:login')
            messages.error(request, msg)
    return render(request, 'accounts/password_reset_confirm.html', {'token': token})


@login_required
@require_http_methods(['GET', 'POST'])
def profile_view(request):
    user = request.user
    role_name = user.role.name if getattr(user, 'role', None) else ('Administrator' if user.is_superuser else 'User')
    student_profile = getattr(user, 'student_profile', None)
    faculty_profile = getattr(user, 'faculty_profile', None)

    if request.method == 'POST' and request.POST.get('action') == 'change_password':
        ok, msg = change_user_password(
            user=user,
            current_password=request.POST.get('current_password', ''),
            new_password=request.POST.get('new_password', ''),
            confirm_password=request.POST.get('confirm_password', ''),
        )
        if ok:
            update_session_auth_hash(request, user)
            messages.success(request, msg)
            return redirect('accounts:profile')
        messages.error(request, msg)

    return render(
        request,
        'accounts/profile.html',
        {
            'profile_user': user,
            'role_name': role_name,
            'student_profile': student_profile,
            'faculty_profile': faculty_profile,
        },
    )


def _send_welcome_email(request, user: User, raw_password: str = '') -> tuple[bool, str | None]:
    if not user.email:
        return False, 'User has no email address.'
    login_url = request.build_absolute_uri(reverse('accounts:login'))
    context = {
        'user': user,
        'role_name': user.role.name if user.role else 'User',
        'department': user.department,
        'login_url': login_url,
        'raw_password': raw_password,
    }
    subject = f'[Gujarat Vidyapith] Portal Account Access ({context["role_name"]})'
    text_body = render_to_string('accounts/emails/user_welcome.txt', context)
    html_body = render_to_string('accounts/emails/user_welcome.html', context)
    msg = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', 'noreply@gujaratvidyapith.org'),
        to=[user.email],
    )
    msg.attach_alternative(html_body, 'text/html')
    try:
        msg.send()
        return True, None
    except Exception as exc:
        return False, str(exc)


@permission_required('admin.access')
def user_list(request):
    from projects.models import Department

    query = request.GET.get('q', '').strip()
    role_id = request.GET.get('role', '').strip()
    dept_id = request.GET.get('dept', '').strip()

    users_qs = User.objects.select_related('role', 'department').order_by('role__name', 'username')
    if query:
        users_qs = users_qs.filter(
            Q(username__icontains=query)
            | Q(full_name__icontains=query)
            | Q(email__icontains=query)
        )
    if role_id:
        users_qs = users_qs.filter(role_id=role_id)
    if dept_id:
        users_qs = users_qs.filter(department_id=dept_id)

    return render(
        request,
        'accounts/user_list.html',
        {
            'users_list': users_qs,
            'roles': Role.objects.order_by('name'),
            'departments': Department.objects.filter(is_active=True).order_by('code'),
            'query': query,
            'selected_role': role_id,
            'selected_dept': dept_id,
        },
    )


@permission_required('admin.access')
def user_create(request):
    if request.method == 'POST':
        form = PortalUserForm(request.POST)
        if form.is_valid():
            user = form.save()
            msg = f'Created account "{user.username}" ({user.role.name}).'
            if form.cleaned_data.get('send_welcome_email'):
                ok, err = _send_welcome_email(request, user, raw_password=form.cleaned_data.get('password', ''))
                if ok:
                    msg += f' Login email sent to {user.email}.'
                else:
                    messages.warning(request, f'Account created, but welcome email failed: {err}')
            messages.success(request, msg)
            return redirect('accounts:user_list')
    else:
        form = PortalUserForm()
    return render(request, 'accounts/user_form.html', {'form': form, 'is_edit': False})


@permission_required('admin.access')
def user_edit(request, pk):
    target_user = get_object_or_404(User, pk=pk)
    if request.method == 'POST':
        form = PortalUserForm(request.POST, instance=target_user)
        if form.is_valid():
            user = form.save()
            msg = f'Updated account "{user.username}".'
            if form.cleaned_data.get('send_welcome_email'):
                ok, err = _send_welcome_email(request, user, raw_password=form.cleaned_data.get('password', ''))
                if ok:
                    msg += f' Account notice emailed to {user.email}.'
                else:
                    messages.warning(request, f'Account updated, but email failed: {err}')
            messages.success(request, msg)
            return redirect('accounts:user_list')
    else:
        form = PortalUserForm(instance=target_user)
    return render(
        request,
        'accounts/user_form.html',
        {'form': form, 'target_user': target_user, 'is_edit': True},
    )


@permission_required('admin.access')
@require_POST
def user_toggle_active(request, pk):
    target_user = get_object_or_404(User, pk=pk)
    if target_user.pk == request.user.pk:
        messages.error(request, 'You cannot deactivate your own currently signed-in account.')
        return redirect('accounts:user_list')
    target_user.is_active = not target_user.is_active
    target_user.save(update_fields=['is_active'])
    state = 'enabled' if target_user.is_active else 'disabled'
    messages.info(request, f'Account "{target_user.username}" is now {state}.')
    return redirect('accounts:user_list')


@permission_required('admin.access')
@require_POST
def user_unlock(request, pk):
    target_user = get_object_or_404(User, pk=pk)
    target_user.account_locked = False
    target_user.failed_attempts = 0
    target_user.save(update_fields=['account_locked', 'failed_attempts'])
    messages.success(request, f'Unlocked account "{target_user.username}".')
    return redirect('accounts:user_list')


@permission_required('admin.access')
@require_POST
def user_delete(request, pk):
    target_user = get_object_or_404(User, pk=pk)
    if target_user.pk == request.user.pk:
        messages.error(request, 'You cannot delete your own currently signed-in account.')
        return redirect('accounts:user_list')
    username = target_user.username
    target_user.delete()
    messages.success(request, f'Deleted user "{username}".')
    return redirect('accounts:user_list')
