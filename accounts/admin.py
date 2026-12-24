from django import forms
from django.contrib import admin

from accounts.models import LoginLog, PasswordReset, Permission, Role, RolePermission, User
from accounts.services import hash_password


class UserAdminForm(forms.ModelForm):
    """Admin form that safely hashes passwords when creating/updating users in /admin/."""

    new_password = forms.CharField(
        required=False,
        widget=forms.PasswordInput(render_value=False),
        help_text='Enter a password to set or change it (will be bcrypt-hashed). Leave blank to keep current password.',
    )

    class Meta:
        model = User
        fields = (
            'username',
            'full_name',
            'email',
            'role',
            'department',
            'is_active',
            'is_staff',
            'is_superuser',
            'account_locked',
            'failed_attempts',
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if 'failed_attempts' in self.fields:
            self.fields['failed_attempts'].required = False

    def save(self, commit=True):
        user = super().save(commit=False)
        if user.failed_attempts is None:
            user.failed_attempts = 0
        raw_pw = self.cleaned_data.get('new_password')
        if raw_pw:
            user.password = hash_password(raw_pw)
        elif not user.pk and not user.password:
            user.set_unusable_password()
        if commit:
            user.save()
        return user


@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):
    list_display = ('name',)


@admin.register(Permission)
class PermissionAdmin(admin.ModelAdmin):
    list_display = ('code', 'description')


@admin.register(RolePermission)
class RolePermissionAdmin(admin.ModelAdmin):
    list_display = ('role', 'permission')


@admin.register(User)
class UserAdmin(admin.ModelAdmin):
    form = UserAdminForm
    list_display = (
        'username',
        'full_name',
        'email',
        'role',
        'department',
        'is_active',
        'account_locked',
        'failed_attempts',
    )
    list_filter = ('role', 'department', 'is_active', 'account_locked', 'is_staff')
    search_fields = ('username', 'full_name', 'email')
    actions = ('unlock_accounts',)

    @admin.action(description='Unlock selected accounts')
    def unlock_accounts(self, request, queryset):
        updated = queryset.update(account_locked=False, failed_attempts=0)
        self.message_user(request, f'Unlocked {updated} account(s).')


@admin.register(LoginLog)
class LoginLogAdmin(admin.ModelAdmin):
    list_display = ('login_time', 'username', 'role', 'status', 'ip_address')
    list_filter = ('status', 'role')
    search_fields = ('username', 'ip_address')


@admin.register(PasswordReset)
class PasswordResetAdmin(admin.ModelAdmin):
    list_display = ('user', 'created_at', 'expires_at', 'used')
