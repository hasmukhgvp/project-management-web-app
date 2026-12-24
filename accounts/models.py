from __future__ import annotations

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.utils import timezone


class Role(models.Model):
    name = models.CharField(max_length=30, unique=True)

    class Meta:
        db_table = 'roles'
        ordering = ['name']

    def __str__(self) -> str:
        return self.name


class Permission(models.Model):
    code = models.CharField(max_length=80, unique=True)
    description = models.CharField(max_length=255, default='', blank=True)

    class Meta:
        db_table = 'permissions'
        ordering = ['code']

    def __str__(self) -> str:
        return self.code


class RolePermission(models.Model):
    role = models.ForeignKey(Role, on_delete=models.CASCADE, related_name='role_permissions')
    permission = models.ForeignKey(Permission, on_delete=models.CASCADE, related_name='role_permissions')

    class Meta:
        db_table = 'role_permissions'
        unique_together = ('role', 'permission')


class UserManager(BaseUserManager):
    def create_user(
        self,
        username: str,
        email: str,
        password: str | None = None,
        full_name: str = '',
        **extra_fields,
    ):
        if not username:
            raise ValueError('Username is required.')
        if not email:
            raise ValueError('Email is required.')
        email = self.normalize_email(email).lower()
        user = self.model(
            username=username.strip(),
            email=email,
            full_name=full_name.strip() or username.strip(),
            **extra_fields,
        )
        if password:
            from accounts.services import hash_password
            user.password = hash_password(password)
        else:
            user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_superuser(
        self,
        username: str,
        email: str,
        password: str | None = None,
        full_name: str = '',
        **extra_fields,
    ):
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        extra_fields.setdefault('is_active', True)
        if not extra_fields.get('role') and not extra_fields.get('role_id'):
            role, _ = Role.objects.get_or_create(name='Administrator')
            extra_fields['role'] = role
        return self.create_user(username, email, password, full_name=full_name, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin):
    username = models.CharField(max_length=80, unique=True, db_index=True)
    full_name = models.CharField(max_length=150)
    email = models.EmailField(max_length=255, unique=True)
    role = models.ForeignKey(Role, null=True, blank=True, on_delete=models.PROTECT, related_name='users')
    department = models.ForeignKey(
        'projects.Department',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='users',
    )
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    failed_attempts = models.IntegerField(default=0)
    account_locked = models.BooleanField(default=False)

    USERNAME_FIELD = 'username'
    REQUIRED_FIELDS = ['email', 'full_name']

    objects = UserManager()

    class Meta:
        db_table = 'users'
        ordering = ['username']

    def __str__(self) -> str:
        return f'{self.full_name} ({self.username})'


class LoginLog(models.Model):
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='login_logs')
    username = models.CharField(max_length=120, null=True, blank=True)
    role = models.CharField(max_length=60, null=True, blank=True)
    login_time = models.DateTimeField(default=timezone.now)
    logout_time = models.DateTimeField(null=True, blank=True)
    ip_address = models.CharField(max_length=120, null=True, blank=True)
    browser = models.CharField(max_length=200, null=True, blank=True)
    os = models.CharField(max_length=200, null=True, blank=True)
    status = models.CharField(max_length=40, default='failed')

    class Meta:
        db_table = 'login_logs'
        ordering = ['-login_time']


class PasswordReset(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='password_resets')
    token = models.CharField(max_length=128, unique=True)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    used = models.BooleanField(default=False)

    class Meta:
        db_table = 'password_resets'
        ordering = ['-created_at']
