from django.contrib import admin

from accounts.models import LoginLog, PasswordReset, Permission, Role, RolePermission, User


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
    list_display = ('username', 'full_name', 'email', 'role', 'is_active', 'account_locked', 'failed_attempts')
    list_filter = ('role', 'is_active', 'account_locked', 'is_staff')
    search_fields = ('username', 'full_name', 'email')


@admin.register(LoginLog)
class LoginLogAdmin(admin.ModelAdmin):
    list_display = ('login_time', 'username', 'role', 'status', 'ip_address')
    list_filter = ('status', 'role')
    search_fields = ('username', 'ip_address')


@admin.register(PasswordReset)
class PasswordResetAdmin(admin.ModelAdmin):
    list_display = ('user', 'created_at', 'expires_at', 'used')
