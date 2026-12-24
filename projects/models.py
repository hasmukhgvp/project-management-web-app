from django.conf import settings
from django.db import models


class Department(models.Model):
    """Academic department within Gujarat Vidyapith."""

    code = models.CharField(max_length=20, unique=True)
    name = models.CharField(max_length=150, unique=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} · {self.name}'


class Program(models.Model):
    """Academic programme managed by the administrator/coordinator."""

    department = models.ForeignKey(
        Department,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='programs',
    )
    code = models.CharField(max_length=30, unique=True)
    name = models.CharField(max_length=150)
    total_semesters = models.PositiveSmallIntegerField(default=4)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['code']

    def __str__(self):
        return f'{self.code} · {self.name}'


class Semester(models.Model):
    """Semester belonging to a programme, managed by the administrator."""

    program = models.ForeignKey(
        Program,
        on_delete=models.CASCADE,
        related_name='semesters',
    )
    number = models.PositiveSmallIntegerField()
    label = models.CharField(max_length=60, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['program__code', 'number']
        unique_together = ('program', 'number')

    def __str__(self):
        display_label = self.label or f'Semester {self.number}'
        return f'{self.program.code} - {display_label}'

    @property
    def display_name(self) -> str:
        return self.label or f'Semester {self.number}'


class Technology(models.Model):
    """Subject or technology domain for projects and faculty specializations."""

    name = models.CharField(max_length=100, unique=True)
    aliases = models.TextField(
        blank=True,
        help_text='Comma-separated synonyms, abbreviations, or sub-topics (e.g., Artificial Intelligence, ML, Deep Learning).',
    )
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        verbose_name_plural = 'Technologies'

    def __str__(self):
        return self.name

    def alias_list(self) -> list[str]:
        return [a.strip() for a in self.aliases.replace(';', ',').split(',') if a.strip()]


class Faculty(models.Model):
    """Department faculty member who guides student projects."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='faculty_profile',
    )
    department = models.ForeignKey(
        Department,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='faculties',
    )
    employee_id = models.CharField(max_length=30, unique=True)
    name = models.CharField(max_length=150)
    email = models.EmailField(blank=True)
    designation = models.CharField(
        max_length=100,
        blank=True,
        default='Assistant Professor',
    )
    specializations = models.ManyToManyField(
        Technology,
        blank=True,
        related_name='faculties',
    )
    max_students = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text='Optional ceiling for maximum students assigned to this faculty. Leave blank for automatic equal balance.',
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        verbose_name_plural = 'Faculties'

    def __str__(self):
        return f'{self.name} ({self.employee_id})'


class Student(models.Model):
    """Student with an individual project and optional assigned faculty guide."""

    class AllocationStatus(models.TextChoices):
        UNASSIGNED = 'UNASSIGNED', 'Unassigned'
        MATCHED = 'MATCHED', 'Specialization Matched'
        RANDOM_FALLBACK = 'RANDOM_FALLBACK', 'Random Fallback'
        MANUAL = 'MANUAL', 'Manual Assignment'

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='student_profile',
    )
    department = models.ForeignKey(
        Department,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='students',
    )
    enrollment_no = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=150)
    email = models.EmailField(blank=True)
    program = models.CharField(max_length=50, default='MCA')
    program_ref = models.ForeignKey(
        Program,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='students',
    )
    semester = models.PositiveSmallIntegerField(default=1)
    project_title = models.CharField(max_length=255, blank=True)
    project_description = models.TextField(blank=True)
    technologies = models.ManyToManyField(
        Technology,
        blank=True,
        related_name='students',
    )
    raw_technologies = models.CharField(
        max_length=255,
        blank=True,
        help_text='Original CSV/submitted technology text for reference if unmatched.',
    )
    assigned_faculty = models.ForeignKey(
        Faculty,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='assigned_students',
    )
    allocation_status = models.CharField(
        max_length=20,
        choices=AllocationStatus.choices,
        default=AllocationStatus.UNASSIGNED,
    )
    is_locked = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['enrollment_no']

    def __str__(self):
        return f'{self.enrollment_no} - {self.name}'


class AllocationRun(models.Model):
    """Audit log entry recorded each time the balanced allocator runs."""

    class Mode(models.TextChoices):
        UNASSIGNED_ONLY = 'unassigned_only', 'Unassigned Students Only'
        RESET_UNLOCKED = 'reset_unlocked', 'Reset Unlocked & Re-allocate'

    created_at = models.DateTimeField(auto_now_add=True)
    run_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )
    department = models.ForeignKey(
        Department,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='allocation_runs',
    )
    mode = models.CharField(
        max_length=30,
        choices=Mode.choices,
        default=Mode.UNASSIGNED_ONLY,
    )
    total_students = models.PositiveIntegerField(default=0)
    active_faculties = models.PositiveIntegerField(default=0)
    assigned_count = models.PositiveIntegerField(default=0)
    matched_count = models.PositiveIntegerField(default=0)
    fallback_count = models.PositiveIntegerField(default=0)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'AllocationRun #{self.pk} ({self.created_at:%Y-%m-%d %H:%M})'
