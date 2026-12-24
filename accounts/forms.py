from django import forms

from accounts.models import Role, User
from accounts.rbac import DEPARTMENT_SCOPED_ROLES
from accounts.services import MIN_PASSWORD_LENGTH, hash_password
from projects.models import Department, Faculty


class PortalUserForm(forms.ModelForm):
    """Administrator form to create or update HOD, Coordinator, Faculty, or Admin accounts."""

    password = forms.CharField(
        required=False,
        widget=forms.PasswordInput(render_value=False, attrs={'placeholder': 'Minimum 6 characters'}),
        label='Password',
    )
    faculty_profile = forms.ModelChoiceField(
        queryset=Faculty.objects.select_related('department').order_by('name'),
        required=False,
        empty_label='-- None / Not linked --',
        label='Link to Faculty Profile (optional)',
    )
    send_welcome_email = forms.BooleanField(
        required=False,
        initial=False,
        label='Send login credentials email to this user',
    )

    class Meta:
        model = User
        fields = ['username', 'full_name', 'email', 'role', 'department', 'is_active']
        widgets = {
            'username': forms.TextInput(attrs={'placeholder': 'e.g., hod.cs@gujaratvidyapith.org'}),
            'full_name': forms.TextInput(attrs={'placeholder': 'e.g., Dr. Asha Patel'}),
            'email': forms.EmailInput(attrs={'placeholder': 'e.g., hod.cs@gujaratvidyapith.org'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['role'].queryset = Role.objects.order_by('name')
        self.fields['role'].required = True
        self.fields['department'].queryset = Department.objects.filter(is_active=True).order_by('code')
        self.fields['department'].required = False
        self.fields['department'].empty_label = '-- All / None --'

        if self.instance and self.instance.pk:
            self.fields['password'].label = 'New Password (leave blank to keep current)'
            self.fields['password'].widget.attrs['placeholder'] = 'Leave blank to keep unchanged'
            existing_fac = getattr(self.instance, 'faculty_profile', None)
            if existing_fac:
                self.fields['faculty_profile'].initial = existing_fac
        else:
            hod_role = Role.objects.filter(name='HOD').first()
            if hod_role:
                self.fields['role'].initial = hod_role

    def clean(self):
        cleaned = super().clean()
        role = cleaned.get('role')
        department = cleaned.get('department')
        raw_pw = cleaned.get('password') or ''
        faculty_profile = cleaned.get('faculty_profile')

        if role and role.name in DEPARTMENT_SCOPED_ROLES and department is None:
            self.add_error(
                'department',
                f'Please select a Department for the {role.name} role so their access is scoped properly.',
            )

        if not self.instance.pk and not raw_pw:
            self.add_error('password', 'Password is required when creating a new account.')
        elif raw_pw and len(raw_pw) < MIN_PASSWORD_LENGTH:
            self.add_error('password', f'Password must be at least {MIN_PASSWORD_LENGTH} characters long.')

        if faculty_profile and faculty_profile.user_id and faculty_profile.user_id != self.instance.pk:
            self.add_error(
                'faculty_profile',
                f'{faculty_profile.name} is already linked to user "{faculty_profile.user.username}".',
            )

        if faculty_profile and department and faculty_profile.department_id and faculty_profile.department_id != department.id:
            self.add_error(
                'faculty_profile',
                f'{faculty_profile.name} belongs to {faculty_profile.department.code}, not {department.code}.',
            )

        return cleaned

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = (user.email or '').strip().lower()
        raw_pw = self.cleaned_data.get('password') or ''
        if raw_pw:
            user.password = hash_password(raw_pw)
            user.account_locked = False
            user.failed_attempts = 0
        if user.role and user.role.name == 'Administrator':
            user.is_staff = True
        if commit:
            user.save()
            selected_fac = self.cleaned_data.get('faculty_profile')
            # Clear previous link if changed
            Faculty.objects.filter(user=user).exclude(
                pk=selected_fac.pk if selected_fac else None
            ).update(user=None)
            if selected_fac is not None:
                selected_fac.user = user
                selected_fac.save(update_fields=['user'])
        return user
