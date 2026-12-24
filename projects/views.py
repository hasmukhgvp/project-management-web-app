from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from accounts.rbac import get_active_view, is_department_scoped, permission_required
from .forms import (
    CSVImportForm,
    DepartmentForm,
    FacultyForm,
    ProgramForm,
    SemesterForm,
    StudentForm,
    StudentProjectSelfForm,
    TechnologyForm,
)
from .models import AllocationRun, Department, Faculty, Program, Semester, Student, Technology
from .services.allocator import run_balanced_allocation
from .services.notifications import send_allocation_emails
from .services.tech_matcher import resync_student_raw_technologies
from .services.csv_io import (
    build_allocations_csv,
    build_allocations_xlsx,
    build_faculties_export_csv,
    build_faculties_export_xlsx,
    build_sample_faculty_csv,
    build_sample_faculty_xlsx,
    build_sample_student_csv,
    build_sample_student_xlsx,
    build_students_export_csv,
    build_students_export_xlsx,
    import_faculties_csv,
    import_students_csv,
)


def _selected_department(request) -> tuple[Department | None, str]:
    if is_department_scoped(request.user):
        dept = getattr(request.user, 'department', None)
        return dept, str(dept.id) if dept else ''
    raw_dept = (request.GET.get('dept') or request.POST.get('dept') or '').strip()
    if not raw_dept:
        return None, ''
    dept = Department.objects.filter(pk=raw_dept).first() if raw_dept.isdigit() else None
    return dept, str(dept.id) if dept else ''


def _scoped_context(request):
    is_scoped = is_department_scoped(request.user)
    scoped_dept = getattr(request.user, 'department', None) if is_scoped else None
    return is_scoped, scoped_dept


def _check_dept_access(request, dept_id: int | None):
    is_scoped, scoped_dept = _scoped_context(request)
    if is_scoped and (scoped_dept is None or dept_id != scoped_dept.id):
        return HttpResponseForbidden('You do not have permission to access records outside your department.')
    return None


@login_required
def dashboard(request):
    """Role-aware workspace dashboard for Admin/Coordinator, Faculty, or Student."""
    active_view = get_active_view(request)

    if active_view == 'Faculty':
        faculty = (
            Faculty.objects.select_related('department')
            .prefetch_related('specializations', 'assigned_students__technologies')
            .filter(Q(user=request.user) | Q(email__iexact=request.user.email))
            .first()
        )
        assigned_students = (
            faculty.assigned_students.prefetch_related('technologies').all()
            if faculty
            else Student.objects.none()
        )
        return render(
            request,
            'projects/faculty_dashboard.html',
            {'faculty': faculty, 'assigned_students': assigned_students},
        )

    if active_view == 'Student':
        student = (
            Student.objects.select_related('assigned_faculty', 'department')
            .prefetch_related('technologies', 'assigned_faculty__specializations')
            .filter(Q(user=request.user) | Q(enrollment_no__iexact=request.user.username))
            .first()
        )
        return render(request, 'projects/student_dashboard.html', {'student': student})

    is_scoped, scoped_dept = _scoped_context(request)
    dept, selected_dept = _selected_department(request)
    if is_scoped and scoped_dept is None:
        student_qs = Student.objects.none()
        faculty_qs = Faculty.objects.none()
        messages.warning(request, 'No department is assigned to your account yet. Please contact the Administrator.')
    else:
        student_qs = Student.objects.filter(department=dept) if dept else Student.objects.all()
        faculty_qs = Faculty.objects.filter(department=dept) if dept else Faculty.objects.all()

    total_students = student_qs.count()
    assigned_students = student_qs.filter(assigned_faculty__isnull=False).count()
    unassigned_students = total_students - assigned_students
    matched_students = student_qs.filter(
        allocation_status=Student.AllocationStatus.MATCHED
    ).count()
    fallback_students = student_qs.filter(
        allocation_status=Student.AllocationStatus.RANDOM_FALLBACK
    ).count()
    manual_students = student_qs.filter(
        allocation_status=Student.AllocationStatus.MANUAL
    ).count()

    faculties = (
        faculty_qs.select_related('department')
        .prefetch_related('specializations')
        .annotate(student_count=Count('assigned_students'))
        .order_by('-is_active', 'name')
    )
    active_faculty_count = sum(1 for f in faculties if f.is_active)
    match_rate = round((matched_students / assigned_students) * 100, 1) if assigned_students else 0.0

    max_load = max((f.student_count for f in faculties), default=0)
    recent_runs = (
        AllocationRun.objects.select_related('run_by', 'department')
        .filter(department=dept)[:5]
        if dept
        else AllocationRun.objects.select_related('run_by', 'department')[:5]
    )

    return render(
        request,
        'projects/dashboard.html',
        {
            'departments': [] if is_scoped else Department.objects.filter(is_active=True),
            'is_dept_scoped': is_scoped,
            'selected_dept': selected_dept,
            'current_dept': dept,
            'total_students': total_students,
            'assigned_students': assigned_students,
            'unassigned_students': unassigned_students,
            'matched_students': matched_students,
            'fallback_students': fallback_students,
            'manual_students': manual_students,
            'active_faculty_count': active_faculty_count,
            'total_faculty_count': len(faculties),
            'match_rate': match_rate,
            'faculties': faculties,
            'max_load': max(max_load, 1),
            'recent_runs': recent_runs,
        },
    )


@login_required
def student_self_project(request):
    """Allow an authenticated student to view/edit their project topic before lock."""
    student = (
        Student.objects.select_related('assigned_faculty')
        .prefetch_related('technologies')
        .filter(Q(user=request.user) | Q(enrollment_no__iexact=request.user.username))
        .first()
    )
    if not student:
        messages.warning(request, 'No student profile is linked to your account.')
        return redirect('projects:dashboard')

    if request.method == 'POST':
        if student.is_locked:
            messages.error(request, 'Your project assignment is locked and cannot be edited.')
            return redirect('projects:dashboard')
        form = StudentProjectSelfForm(request.POST, instance=student)
        if form.is_valid():
            form.save()
            messages.success(request, 'Your project details have been updated.')
            return redirect('projects:dashboard')
    else:
        form = StudentProjectSelfForm(instance=student)

    return render(
        request,
        'projects/student_self_project.html',
        {'student': student, 'form': form},
    )


@permission_required('coordinator.access')
def technology_list(request):
    """List technologies, handle inline creation, and auto-resync student tags."""
    if request.method == 'POST':
        form = TechnologyForm(request.POST)
        if form.is_valid():
            tech = form.save()
            updated_students, linked_tags = resync_student_raw_technologies()
            msg = f'Added technology "{tech.name}".'
            if linked_tags:
                msg += f' Automatically linked {linked_tags} unmatched student tag(s) across {updated_students} student(s).'
            messages.success(request, msg)
            return redirect('projects:technology_list')
    else:
        form = TechnologyForm()

    technologies = Technology.objects.annotate(
        faculty_count=Count('faculties', distinct=True),
        student_count=Count('students', distinct=True),
    )
    return render(
        request,
        'projects/technology_list.html',
        {'technologies': technologies, 'form': form},
    )


@permission_required('coordinator.access')
def technology_edit(request, pk):
    """Edit an existing technology and resync unmatched student raw tags."""
    tech = get_object_or_404(Technology, pk=pk)
    if request.method == 'POST':
        form = TechnologyForm(request.POST, instance=tech)
        if form.is_valid():
            form.save()
            updated_students, linked_tags = resync_student_raw_technologies()
            msg = f'Updated technology "{tech.name}".'
            if linked_tags:
                msg += f' Automatically linked {linked_tags} unmatched student tag(s) across {updated_students} student(s).'
            messages.success(request, msg)
            return redirect('projects:technology_list')
    else:
        form = TechnologyForm(instance=tech)

    return render(
        request,
        'projects/technology_edit.html',
        {'form': form, 'tech': tech},
    )


@permission_required('admin.access')
@require_POST
def technology_delete(request, pk):
    """Delete a technology."""
    tech = get_object_or_404(Technology, pk=pk)
    name = tech.name
    tech.delete()
    messages.success(request, f'Deleted technology "{name}".')
    return redirect('projects:technology_list')


@permission_required('admin.access')
def department_list(request):
    """Manage academic departments across the university."""
    if request.method == 'POST':
        form = DepartmentForm(request.POST)
        if form.is_valid():
            dept = form.save()
            messages.success(request, f'Added department "{dept.code}".')
            return redirect('projects:department_list')
    else:
        form = DepartmentForm()

    departments = Department.objects.annotate(
        faculty_count=Count('faculties', distinct=True),
        student_count=Count('students', distinct=True),
        program_count=Count('programs', distinct=True),
    )
    return render(
        request,
        'projects/department_list.html',
        {'departments': departments, 'form': form},
    )


@permission_required('admin.access')
def department_edit(request, pk):
    dept = get_object_or_404(Department, pk=pk)
    if request.method == 'POST':
        form = DepartmentForm(request.POST, instance=dept)
        if form.is_valid():
            form.save()
            messages.success(request, f'Updated department "{dept.code}".')
            return redirect('projects:department_list')
    else:
        form = DepartmentForm(instance=dept)
    return render(request, 'projects/department_edit.html', {'form': form, 'department': dept})


@permission_required('admin.access')
@require_POST
def department_toggle_active(request, pk):
    dept = get_object_or_404(Department, pk=pk)
    dept.is_active = not dept.is_active
    dept.save(update_fields=['is_active'])
    return redirect('projects:department_list')


@permission_required('admin.access')
@require_POST
def department_delete(request, pk):
    dept = get_object_or_404(Department, pk=pk)
    code = dept.code
    dept.delete()
    messages.success(request, f'Deleted department "{code}".')
    return redirect('projects:department_list')


@permission_required('coordinator.access')
def program_list(request):
    """Manage academic programmes and semesters shown in student registration."""
    is_scoped, scoped_dept = _scoped_context(request)
    if is_scoped and scoped_dept is None:
        messages.error(request, 'No department is assigned to your account.')
        return redirect('projects:dashboard')

    program_form = ProgramForm(scoped_department=scoped_dept)
    semester_form = SemesterForm(scoped_department=scoped_dept)

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'create_program':
            program_form = ProgramForm(request.POST, scoped_department=scoped_dept)
            if program_form.is_valid():
                program = program_form.save(commit=False)
                if is_scoped:
                    program.department = scoped_dept
                program.save()
                if program_form.cleaned_data.get('auto_create_semesters'):
                    for num in range(1, program.total_semesters + 1):
                        Semester.objects.get_or_create(
                            program=program,
                            number=num,
                            defaults={'label': f'Semester {num}', 'is_active': True},
                        )
                messages.success(request, f'Added programme "{program.code}".')
                return redirect('projects:program_list')
        elif action == 'create_semester':
            semester_form = SemesterForm(request.POST, scoped_department=scoped_dept)
            if semester_form.is_valid():
                sem = semester_form.save()
                messages.success(request, f'Added {sem} successfully.')
                return redirect('projects:program_list')

    programs = Program.objects.select_related('department').prefetch_related('semesters').all()
    if is_scoped:
        programs = programs.filter(department=scoped_dept)
    return render(
        request,
        'projects/program_list.html',
        {
            'programs': programs,
            'program_form': program_form,
            'semester_form': semester_form,
        },
    )


@permission_required('coordinator.access')
def program_edit(request, pk):
    """Edit an academic programme."""
    program = get_object_or_404(Program, pk=pk)
    denied = _check_dept_access(request, program.department_id)
    if denied:
        return denied
    is_scoped, scoped_dept = _scoped_context(request)
    if request.method == 'POST':
        form = ProgramForm(request.POST, instance=program, scoped_department=scoped_dept)
        if form.is_valid():
            saved = form.save(commit=False)
            if is_scoped:
                saved.department = scoped_dept
            saved.save()
            messages.success(request, f'Updated programme "{program.code}".')
            return redirect('projects:program_list')
    else:
        form = ProgramForm(instance=program, scoped_department=scoped_dept)
    return render(request, 'projects/program_edit.html', {'form': form, 'program': program})


@permission_required('coordinator.access')
@require_POST
def program_toggle_active(request, pk):
    program = get_object_or_404(Program, pk=pk)
    denied = _check_dept_access(request, program.department_id)
    if denied:
        return denied
    program.is_active = not program.is_active
    program.save(update_fields=['is_active'])
    state = 'enabled' if program.is_active else 'disabled'
    messages.info(request, f'Programme {program.code} is now {state}.')
    return redirect('projects:program_list')


@permission_required('coordinator.access')
@require_POST
def program_delete(request, pk):
    program = get_object_or_404(Program, pk=pk)
    denied = _check_dept_access(request, program.department_id)
    if denied:
        return denied
    code = program.code
    program.delete()
    messages.success(request, f'Deleted programme "{code}".')
    return redirect('projects:program_list')


@permission_required('coordinator.access')
@require_POST
def semester_toggle_active(request, pk):
    semester = get_object_or_404(Semester.objects.select_related('program'), pk=pk)
    denied = _check_dept_access(request, semester.program.department_id)
    if denied:
        return denied
    semester.is_active = not semester.is_active
    semester.save(update_fields=['is_active'])
    return redirect('projects:program_list')


@permission_required('coordinator.access')
@require_POST
def semester_delete(request, pk):
    semester = get_object_or_404(Semester.objects.select_related('program'), pk=pk)
    denied = _check_dept_access(request, semester.program.department_id)
    if denied:
        return denied
    semester.delete()
    messages.success(request, 'Removed semester.')
    return redirect('projects:program_list')


def _filtered_faculties(request):
    """Build filtered faculty queryset shared across list and export views."""
    is_scoped, scoped_dept = _scoped_context(request)
    query = request.GET.get('q', '').strip()
    dept, selected_dept = _selected_department(request)
    tech_id = request.GET.get('tech', '').strip()
    status = request.GET.get('status', '').strip()

    if is_scoped and scoped_dept is None:
        return Faculty.objects.none(), {
            'query': query,
            'selected_dept': '',
            'selected_tech': tech_id,
            'selected_status': status,
            'is_dept_scoped': is_scoped,
        }

    faculties = Faculty.objects.select_related('department').prefetch_related('specializations').annotate(
        student_count=Count('assigned_students')
    )
    if dept:
        faculties = faculties.filter(department=dept)
    if query:
        faculties = faculties.filter(
            Q(name__icontains=query)
            | Q(employee_id__icontains=query)
            | Q(email__icontains=query)
        )
    if tech_id:
        faculties = faculties.filter(specializations__id=tech_id)
    if status == 'active':
        faculties = faculties.filter(is_active=True)
    elif status == 'inactive':
        faculties = faculties.filter(is_active=False)

    return faculties.distinct(), {
        'query': query,
        'selected_dept': selected_dept,
        'selected_tech': tech_id,
        'selected_status': status,
        'is_dept_scoped': is_scoped,
    }


@permission_required('coordinator.access')
def faculty_list(request):
    """List faculties with search, department, and specialization filtering."""
    is_scoped, scoped_dept = _scoped_context(request)
    if is_scoped and scoped_dept is None:
        messages.error(request, 'No department is assigned to your account.')
        return redirect('projects:dashboard')

    faculties, filters = _filtered_faculties(request)
    return render(
        request,
        'projects/faculty_list.html',
        {
            'faculties': faculties,
            'departments': [] if is_scoped else Department.objects.filter(is_active=True),
            'technologies': Technology.objects.all(),
            **filters,
        },
    )


@permission_required('coordinator.access')
def faculty_create(request):
    """Create a new faculty profile."""
    is_scoped, scoped_dept = _scoped_context(request)
    if is_scoped and scoped_dept is None:
        messages.error(request, 'No department is assigned to your account.')
        return redirect('projects:dashboard')

    if request.method == 'POST':
        form = FacultyForm(request.POST, scoped_department=scoped_dept)
        if form.is_valid():
            faculty = form.save(commit=False)
            if is_scoped:
                faculty.department = scoped_dept
            faculty.save()
            form.save_m2m()
            messages.success(request, f'Added faculty "{faculty.name}".')
            return redirect('projects:faculty_list')
    else:
        form = FacultyForm(scoped_department=scoped_dept)
    return render(request, 'projects/faculty_form.html', {'form': form, 'is_edit': False})


@permission_required('coordinator.access')
def faculty_edit(request, pk):
    """Edit an existing faculty profile."""
    faculty = get_object_or_404(Faculty, pk=pk)
    denied = _check_dept_access(request, faculty.department_id)
    if denied:
        return denied
    is_scoped, scoped_dept = _scoped_context(request)
    if request.method == 'POST':
        form = FacultyForm(request.POST, instance=faculty, scoped_department=scoped_dept)
        if form.is_valid():
            saved = form.save(commit=False)
            if is_scoped:
                saved.department = scoped_dept
            saved.save()
            form.save_m2m()
            messages.success(request, f'Updated faculty "{faculty.name}".')
            return redirect('projects:faculty_list')
    else:
        form = FacultyForm(instance=faculty, scoped_department=scoped_dept)
    return render(
        request,
        'projects/faculty_form.html',
        {'form': form, 'faculty': faculty, 'is_edit': True},
    )


@permission_required('coordinator.access')
@require_POST
def faculty_toggle_active(request, pk):
    """Toggle faculty active availability for project assignments."""
    faculty = get_object_or_404(Faculty, pk=pk)
    denied = _check_dept_access(request, faculty.department_id)
    if denied:
        return denied
    faculty.is_active = not faculty.is_active
    faculty.save(update_fields=['is_active'])
    state = 'active' if faculty.is_active else 'inactive'
    messages.info(request, f'{faculty.name} is now {state}.')
    return redirect('projects:faculty_list')


@permission_required('coordinator.access')
@require_POST
def faculty_set_max_students(request, pk):
    """Set or clear a faculty member's max_students ceiling inline."""
    faculty = get_object_or_404(Faculty, pk=pk)
    denied = _check_dept_access(request, faculty.department_id)
    if denied:
        return denied
    raw_val = (request.POST.get('max_students') or '').strip()
    if not raw_val:
        faculty.max_students = None
        faculty.save(update_fields=['max_students'])
        messages.info(request, f'Cleared max student limit for {faculty.name} (auto-balance).')
    else:
        try:
            limit = int(raw_val)
            if limit < 0:
                raise ValueError
            faculty.max_students = limit
            faculty.save(update_fields=['max_students'])
            messages.success(request, f'Set max students for {faculty.name} to {limit}.')
        except ValueError:
            messages.error(request, 'Max students must be a whole number (0 or greater), or blank for auto.')
    return redirect(request.POST.get('next') or 'projects:faculty_list')


@permission_required('coordinator.access')
@require_POST
def faculty_delete(request, pk):
    """Delete a faculty profile."""
    faculty = get_object_or_404(Faculty, pk=pk)
    denied = _check_dept_access(request, faculty.department_id)
    if denied:
        return denied
    name = faculty.name
    faculty.delete()
    messages.success(request, f'Deleted faculty "{name}".')
    return redirect('projects:faculty_list')


def _filtered_students(request):
    """Build filtered student queryset shared across list, export, and report views."""
    is_scoped, scoped_dept = _scoped_context(request)
    query = request.GET.get('q', '').strip()
    dept, selected_dept = _selected_department(request)
    tech_id = request.GET.get('tech', '').strip()
    faculty_id = request.GET.get('faculty', '').strip()
    status = request.GET.get('status', '').strip()

    if is_scoped and scoped_dept is None:
        return Student.objects.none(), {
            'query': query,
            'selected_dept': '',
            'selected_tech': tech_id,
            'selected_faculty': faculty_id,
            'selected_status': status,
        }

    students = Student.objects.select_related('assigned_faculty', 'department').prefetch_related('technologies')
    if dept:
        students = students.filter(department=dept)
    if query:
        students = students.filter(
            Q(enrollment_no__icontains=query)
            | Q(name__icontains=query)
            | Q(project_title__icontains=query)
        )
    if tech_id == 'none':
        students = students.filter(technologies__isnull=True)
    elif tech_id:
        students = students.filter(technologies__id=tech_id)
    if faculty_id == 'unassigned':
        students = students.filter(assigned_faculty__isnull=True)
    elif faculty_id:
        students = students.filter(assigned_faculty_id=faculty_id)
    if status:
        students = students.filter(allocation_status=status)

    return students.distinct(), {
        'query': query,
        'selected_dept': selected_dept,
        'selected_tech': tech_id,
        'selected_faculty': faculty_id,
        'selected_status': status,
    }


@permission_required('coordinator.access')
def student_list(request):
    """List students with filtering and quick reassignment controls."""
    is_scoped, scoped_dept = _scoped_context(request)
    if is_scoped and scoped_dept is None:
        messages.error(request, 'No department is assigned to your account.')
        return redirect('projects:dashboard')

    students, filters = _filtered_students(request)
    faculty_qs = Faculty.objects.filter(is_active=True)
    if is_scoped:
        faculty_qs = faculty_qs.filter(department=scoped_dept)

    return render(
        request,
        'projects/student_list.html',
        {
            'students': students,
            'departments': [] if is_scoped else Department.objects.filter(is_active=True),
            'is_dept_scoped': is_scoped,
            'technologies': Technology.objects.all(),
            'faculties': faculty_qs,
            'status_choices': Student.AllocationStatus.choices,
            **filters,
        },
    )


def _save_student_form(form: StudentForm, previous_faculty_id, *, forced_department=None):
    """Save student form and keep allocation_status consistent with faculty edits."""
    student = form.save(commit=False)
    if forced_department is not None:
        student.department = forced_department
    if student.assigned_faculty_id is None:
        student.allocation_status = Student.AllocationStatus.UNASSIGNED
    elif student.assigned_faculty_id != previous_faculty_id:
        student.allocation_status = Student.AllocationStatus.MANUAL
    student.save()
    form.save_m2m()
    return student


@permission_required('coordinator.access')
def student_create(request):
    """Create a new student and project record."""
    is_scoped, scoped_dept = _scoped_context(request)
    if is_scoped and scoped_dept is None:
        messages.error(request, 'No department is assigned to your account.')
        return redirect('projects:dashboard')

    if request.method == 'POST':
        form = StudentForm(request.POST, scoped_department=scoped_dept)
        if form.is_valid():
            student = _save_student_form(
                form,
                previous_faculty_id=None,
                forced_department=scoped_dept if is_scoped else None,
            )
            messages.success(request, f'Added student "{student.name}".')
            return redirect('projects:student_list')
    else:
        form = StudentForm(scoped_department=scoped_dept)
    return render(request, 'projects/student_form.html', {'form': form, 'is_edit': False})


@permission_required('coordinator.access')
def student_edit(request, pk):
    """Edit an existing student and project record."""
    student = get_object_or_404(Student, pk=pk)
    denied = _check_dept_access(request, student.department_id)
    if denied:
        return denied
    is_scoped, scoped_dept = _scoped_context(request)
    previous_faculty_id = student.assigned_faculty_id
    if request.method == 'POST':
        form = StudentForm(request.POST, instance=student, scoped_department=scoped_dept)
        if form.is_valid():
            _save_student_form(
                form,
                previous_faculty_id=previous_faculty_id,
                forced_department=scoped_dept if is_scoped else None,
            )
            messages.success(request, f'Updated student "{student.name}".')
            return redirect('projects:student_list')
    else:
        form = StudentForm(instance=student, scoped_department=scoped_dept)
    return render(
        request,
        'projects/student_form.html',
        {'form': form, 'student': student, 'is_edit': True},
    )


@permission_required('coordinator.access')
@require_POST
def student_delete(request, pk):
    """Delete a student record."""
    student = get_object_or_404(Student, pk=pk)
    denied = _check_dept_access(request, student.department_id)
    if denied:
        return denied
    name = student.name
    student.delete()
    messages.success(request, f'Deleted student "{name}".')
    return redirect('projects:student_list')


@permission_required('coordinator.access')
@require_POST
def student_toggle_lock(request, pk):
    """Lock or unlock a student's faculty assignment."""
    student = get_object_or_404(Student, pk=pk)
    denied = _check_dept_access(request, student.department_id)
    if denied:
        return denied
    student.is_locked = not student.is_locked
    student.save(update_fields=['is_locked'])
    state = 'locked' if student.is_locked else 'unlocked'
    messages.info(request, f'Assignment for {student.name} is now {state}.')
    return redirect(request.POST.get('next') or 'projects:student_list')


@permission_required('coordinator.access')
@require_POST
def student_quick_assign(request, pk):
    """Manually assign or unassign a faculty guide directly from the list."""
    student = get_object_or_404(Student, pk=pk)
    denied = _check_dept_access(request, student.department_id)
    if denied:
        return denied
    faculty_id = request.POST.get('faculty_id', '').strip()
    if not faculty_id:
        student.assigned_faculty = None
        student.allocation_status = Student.AllocationStatus.UNASSIGNED
        student.save(update_fields=['assigned_faculty', 'allocation_status'])
        messages.info(request, f'Cleared faculty assignment for {student.name}.')
    else:
        faculty = get_object_or_404(Faculty, pk=faculty_id)
        if _check_dept_access(request, faculty.department_id):
            return HttpResponseForbidden('Selected faculty belongs to another department.')
        if student.department_id and faculty.department_id and student.department_id != faculty.department_id:
            messages.error(
                request,
                f'Cannot assign {student.name} ({student.department.code}) to {faculty.name} ({faculty.department.code}). Keep departments separate.',
            )
            return redirect(request.POST.get('next') or 'projects:student_list')
        student.assigned_faculty = faculty
        student.allocation_status = Student.AllocationStatus.MANUAL
        student.save(update_fields=['assigned_faculty', 'allocation_status'])
        messages.success(request, f'Manually assigned {student.name} to {faculty.name}.')
    return redirect(request.POST.get('next') or 'projects:student_list')


def _handle_csv_import(
    request,
    *,
    importer_fn,
    title,
    sample_url_name,
    sample_xlsx_url_name,
    back_url_name,
    expected_columns,
    show_create_missing_option=False,
):
    """Shared handler for Faculty and Student CSV/Excel bulk import pages."""
    is_scoped, scoped_dept = _scoped_context(request)
    if is_scoped and scoped_dept is None:
        messages.error(request, 'No department is assigned to your account.')
        return redirect('projects:dashboard')

    if request.method == 'POST':
        form = CSVImportForm(request.POST, request.FILES, scoped_department=scoped_dept)
        if form.is_valid():
            try:
                kwargs = {
                    'default_department': scoped_dept if is_scoped else form.cleaned_data.get('default_department'),
                    'enforce_department': scoped_dept if is_scoped else None,
                }
                if show_create_missing_option:
                    kwargs['create_missing_techs'] = form.cleaned_data.get('create_missing_techs', False)
                created, updated, row_notices = importer_fn(form.cleaned_data['csv_file'], **kwargs)
                messages.success(
                    request,
                    f'Import complete: {created} created, {updated} updated.',
                )
                for notice in row_notices[:12]:
                    messages.warning(request, notice)
                if len(row_notices) > 12:
                    messages.info(request, f'...and {len(row_notices) - 12} more import notice(s).')
                return redirect(back_url_name)
            except Exception as exc:
                messages.error(request, f'File import failed: {exc}')
    else:
        form = CSVImportForm(scoped_department=scoped_dept)

    return render(
        request,
        'projects/import_csv.html',
        {
            'form': form,
            'title': title,
            'sample_url_name': sample_url_name,
            'sample_xlsx_url_name': sample_xlsx_url_name,
            'back_url_name': back_url_name,
            'expected_columns': expected_columns,
            'show_create_missing_option': show_create_missing_option,
        },
    )


@permission_required('coordinator.access')
def faculty_import(request):
    return _handle_csv_import(
        request,
        importer_fn=import_faculties_csv,
        title='Import Faculties (Excel / CSV)',
        sample_url_name='projects:faculty_sample_csv',
        sample_xlsx_url_name='projects:faculty_sample_xlsx',
        back_url_name='projects:faculty_list',
        expected_columns='employee_id, name, department, email, designation, max_students, specializations, is_active',
    )


@permission_required('coordinator.access')
def student_import(request):
    return _handle_csv_import(
        request,
        importer_fn=import_students_csv,
        title='Import Students (Excel / CSV)',
        sample_url_name='projects:student_sample_csv',
        sample_xlsx_url_name='projects:student_sample_xlsx',
        back_url_name='projects:student_list',
        expected_columns='enrollment_no, name, department, email, program, semester, project_title, project_description, technologies',
        show_create_missing_option=True,
    )


@permission_required('coordinator.access')
def faculty_sample_csv(request):
    response = HttpResponse(build_sample_faculty_csv(), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="sample_faculties.csv"'
    return response


@permission_required('coordinator.access')
def faculty_sample_xlsx(request):
    response = HttpResponse(
        build_sample_faculty_xlsx(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = 'attachment; filename="sample_faculties.xlsx"'
    return response


@permission_required('coordinator.access')
def student_sample_csv(request):
    response = HttpResponse(build_sample_student_csv(), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="sample_students.csv"'
    return response


@permission_required('coordinator.access')
def student_sample_xlsx(request):
    response = HttpResponse(
        build_sample_student_xlsx(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = 'attachment; filename="sample_students.xlsx"'
    return response


@permission_required('coordinator.access')
def allocation_panel(request):
    """Run balanced random allocation (strictly per department) and inspect distribution."""
    is_scoped, scoped_dept = _scoped_context(request)
    if is_scoped and scoped_dept is None:
        messages.error(request, 'No department is assigned to your account.')
        return redirect('projects:dashboard')

    active_departments = list(Department.objects.filter(is_active=True).order_by('code'))
    dept, selected_dept = _selected_department(request)
    if not is_scoped and dept is None and active_departments:
        dept = active_departments[0]
        selected_dept = str(dept.id)
    if request.method == 'POST':
        mode = request.POST.get('mode', AllocationRun.Mode.UNASSIGNED_ONLY)
        if mode not in {AllocationRun.Mode.UNASSIGNED_ONLY, AllocationRun.Mode.RESET_UNLOCKED}:
            mode = AllocationRun.Mode.UNASSIGNED_ONLY
        try:
            result = run_balanced_allocation(mode=mode, department=dept, user=request.user)
            if result.assigned_count == 0:
                messages.info(request, result.message)
            else:
                messages.success(request, result.message)
        except ValueError as exc:
            messages.error(request, str(exc))
        target_url = reverse('projects:allocation_panel')
        if selected_dept:
            target_url = f'{target_url}?dept={selected_dept}'
        return redirect(target_url)

    faculty_qs = Faculty.objects.filter(is_active=True)
    student_qs = Student.objects.all()
    if dept:
        faculty_qs = faculty_qs.filter(department=dept)
        student_qs = student_qs.filter(department=dept)

    faculties = (
        faculty_qs.select_related('department')
        .prefetch_related('specializations', 'assigned_students__technologies')
        .annotate(student_count=Count('assigned_students'))
        .order_by('name')
    )
    total_students = student_qs.count()
    unassigned_count = student_qs.filter(assigned_faculty__isnull=True).count()
    assigned_count = total_students - unassigned_count
    locked_count = student_qs.filter(is_locked=True).count()
    active_count = faculties.count()
    expected_range = (
        f'{total_students // active_count}–{(total_students + active_count - 1) // active_count}'
        if active_count
        else 'N/A'
    )
    runs = (
        AllocationRun.objects.select_related('run_by', 'department').filter(department=dept)[:10]
        if dept
        else AllocationRun.objects.select_related('run_by', 'department')[:10]
    )

    return render(
        request,
        'projects/allocation_panel.html',
        {
            'departments': [] if is_scoped else Department.objects.filter(is_active=True),
            'is_dept_scoped': is_scoped,
            'selected_dept': selected_dept,
            'current_dept': dept,
            'faculties': faculties,
            'total_students': total_students,
            'assigned_count': assigned_count,
            'unassigned_count': unassigned_count,
            'locked_count': locked_count,
            'active_count': active_count,
            'expected_range': expected_range,
            'runs': runs,
        },
    )


@permission_required('coordinator.access')
@require_POST
def send_allocation_emails_view(request):
    """Send allocation notification emails to assigned students and faculties."""
    is_scoped, scoped_dept = _scoped_context(request)
    if is_scoped and scoped_dept is None:
        messages.error(request, 'No department is assigned to your account.')
        return redirect('projects:dashboard')
    dept, selected_dept = _selected_department(request)
    try:
        dispatch = send_allocation_emails(department=dept)
        if dispatch.students_sent == 0 and dispatch.faculties_sent == 0 and dispatch.students_skipped == 0 and dispatch.faculties_skipped == 0:
            messages.info(request, 'No assigned students found to send notifications.')
        else:
            messages.success(request, dispatch.summary_message)
        for err in dispatch.errors[:8]:
            messages.warning(request, f'Email error: {err}')
    except ValueError as exc:
        messages.error(request, str(exc))

    target_url = reverse('projects:allocation_panel')
    if selected_dept:
        target_url = f'{target_url}?dept={selected_dept}'
    return redirect(target_url)


@permission_required('coordinator.access')
@require_POST
def clear_all_allocations(request):
    """Clear all faculty assignments (including locked) for the selected/scoped department."""
    is_scoped, scoped_dept = _scoped_context(request)
    if is_scoped and scoped_dept is None:
        messages.error(request, 'No department is assigned to your account.')
        return redirect('projects:dashboard')

    dept, selected_dept = _selected_department(request)
    if dept is None and Department.objects.filter(is_active=True).exists():
        messages.error(request, 'Please select a specific department before removing allocations.')
        return redirect('projects:allocation_panel')

    qs = Student.objects.filter(department=dept) if dept else Student.objects.all()
    cleared_count = qs.filter(Q(assigned_faculty__isnull=False) | Q(is_locked=True)).update(
        assigned_faculty=None,
        allocation_status=Student.AllocationStatus.UNASSIGNED,
        is_locked=False,
    )
    scope_text = f' for {dept.code}' if dept else ''
    messages.success(request, f'Removed allocations for {cleared_count} student(s){scope_text}.')

    target_url = reverse('projects:allocation_panel')
    if selected_dept:
        target_url = f'{target_url}?dept={selected_dept}'
    return redirect(target_url)


@permission_required('coordinator.access')
@require_POST
def clear_allocation_history(request):
    """Delete recorded AllocationRun history (scoped to department when selected or HOD)."""
    is_scoped, scoped_dept = _scoped_context(request)
    if is_scoped and scoped_dept is None:
        messages.error(request, 'No department is assigned to your account.')
        return redirect('projects:dashboard')

    dept, selected_dept = _selected_department(request)
    qs = AllocationRun.objects.filter(department=dept) if dept else AllocationRun.objects.all()
    deleted_count, _ = qs.delete()
    scope_text = f' for {dept.code}' if dept else ''
    messages.success(request, f'Removed {deleted_count} allocation history record(s){scope_text}.')

    next_url = request.POST.get('next')
    if next_url:
        return redirect(next_url)
    target_url = reverse('projects:allocation_panel')
    if selected_dept:
        target_url = f'{target_url}?dept={selected_dept}'
    return redirect(target_url)


@permission_required('coordinator.access')
def export_faculties_csv(request):
    """Download faculty list in re-importable CSV format."""
    faculties, _ = _filtered_faculties(request)
    csv_data = build_faculties_export_csv(faculties)
    response = HttpResponse(csv_data, content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="gv_faculties_export.csv"'
    return response


@permission_required('coordinator.access')
def export_faculties_xlsx(request):
    """Download faculty list in re-importable Excel (.xlsx) format."""
    faculties, _ = _filtered_faculties(request)
    xlsx_bytes = build_faculties_export_xlsx(faculties)
    response = HttpResponse(
        xlsx_bytes,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = 'attachment; filename="gv_faculties_export.xlsx"'
    return response


@permission_required('coordinator.access')
def export_students_csv(request):
    """Download student list in re-importable CSV format."""
    students, _ = _filtered_students(request)
    csv_data = build_students_export_csv(students)
    response = HttpResponse(csv_data, content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="gv_students_export.csv"'
    return response


@permission_required('coordinator.access')
def export_students_xlsx(request):
    """Download student list in re-importable Excel (.xlsx) format."""
    students, _ = _filtered_students(request)
    xlsx_bytes = build_students_export_xlsx(students)
    response = HttpResponse(
        xlsx_bytes,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = 'attachment; filename="gv_students_export.xlsx"'
    return response


@permission_required('coordinator.access')
def export_allocations_csv(request):
    """Download student-faculty allocations as CSV."""
    students, _ = _filtered_students(request)
    csv_data = build_allocations_csv(students)
    response = HttpResponse(csv_data, content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = 'attachment; filename="gv_project_allocations.csv"'
    return response


@permission_required('coordinator.access')
def export_allocations_xlsx(request):
    """Download student-faculty allocations as an Excel (.xlsx) workbook."""
    students, _ = _filtered_students(request)
    xlsx_bytes = build_allocations_xlsx(students)
    response = HttpResponse(
        xlsx_bytes,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = 'attachment; filename="gv_project_allocations.xlsx"'
    return response


@permission_required('coordinator.access')
def allocation_report(request):
    """Print-ready allocation report across departments or for a selected department."""
    is_scoped, scoped_dept = _scoped_context(request)
    if is_scoped and scoped_dept is None:
        messages.error(request, 'No department is assigned to your account.')
        return redirect('projects:dashboard')
    dept, selected_dept = _selected_department(request)
    faculty_qs = Faculty.objects.filter(is_active=True)
    student_qs = Student.objects.all()
    if dept:
        faculty_qs = faculty_qs.filter(department=dept)
        student_qs = student_qs.filter(department=dept)

    faculties = (
        faculty_qs.select_related('department')
        .prefetch_related('specializations', 'assigned_students__technologies')
        .annotate(student_count=Count('assigned_students'))
        .order_by('name')
    )
    unassigned_students = student_qs.filter(assigned_faculty__isnull=True).prefetch_related('technologies')
    return render(
        request,
        'projects/report_print.html',
        {
            'departments': [] if is_scoped else Department.objects.filter(is_active=True),
            'is_dept_scoped': is_scoped,
            'selected_dept': selected_dept,
            'current_dept': dept,
            'faculties': faculties,
            'unassigned_students': unassigned_students,
            'total_students': student_qs.count(),
            'assigned_students': student_qs.filter(assigned_faculty__isnull=False).count(),
        },
    )
