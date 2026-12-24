from django.contrib import admin

from .models import AllocationRun, Department, Faculty, Program, Semester, Student, Technology


@admin.register(Department)
class DepartmentAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'is_active', 'created_at')
    list_filter = ('is_active',)
    search_fields = ('code', 'name')


class SemesterInline(admin.TabularInline):
    model = Semester
    extra = 1


@admin.register(Program)
class ProgramAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'department', 'total_semesters', 'is_active', 'created_at')
    list_filter = ('department', 'is_active')
    search_fields = ('code', 'name')
    inlines = [SemesterInline]


@admin.register(Semester)
class SemesterAdmin(admin.ModelAdmin):
    list_display = ('program', 'number', 'label', 'is_active')
    list_filter = ('program', 'is_active')


@admin.register(Technology)
class TechnologyAdmin(admin.ModelAdmin):
    list_display = ('name', 'aliases', 'description', 'created_at')
    search_fields = ('name', 'aliases')


@admin.register(Faculty)
class FacultyAdmin(admin.ModelAdmin):
    list_display = ('employee_id', 'name', 'department', 'designation', 'max_students', 'is_active', 'assigned_count')
    list_filter = ('is_active', 'specializations')
    search_fields = ('employee_id', 'name', 'email')
    filter_horizontal = ('specializations',)

    def assigned_count(self, obj):
        return obj.assigned_students.count()

    assigned_count.short_description = 'Assigned Students'


@admin.register(Student)
class StudentAdmin(admin.ModelAdmin):
    list_display = (
        'enrollment_no',
        'name',
        'program',
        'semester',
        'project_title',
        'assigned_faculty',
        'allocation_status',
        'is_locked',
    )
    list_filter = ('program', 'semester', 'allocation_status', 'is_locked', 'technologies', 'assigned_faculty')
    search_fields = ('enrollment_no', 'name', 'project_title')
    filter_horizontal = ('technologies',)


@admin.register(AllocationRun)
class AllocationRunAdmin(admin.ModelAdmin):
    list_display = (
        'id',
        'created_at',
        'run_by',
        'mode',
        'total_students',
        'active_faculties',
        'assigned_count',
        'matched_count',
        'fallback_count',
    )
    readonly_fields = (
        'created_at',
        'run_by',
        'mode',
        'total_students',
        'active_faculties',
        'assigned_count',
        'matched_count',
        'fallback_count',
        'notes',
    )
