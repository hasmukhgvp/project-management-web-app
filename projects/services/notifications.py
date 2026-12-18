from collections import defaultdict
from dataclasses import dataclass, field

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, get_connection
from django.template.loader import render_to_string

from projects.models import Department, Faculty, Student
from projects.services.csv_io import build_allocations_xlsx


@dataclass
class EmailDispatchResult:
    students_sent: int = 0
    students_skipped: int = 0
    faculties_sent: int = 0
    faculties_skipped: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def summary_message(self) -> str:
        return (
            f'Emails sent: {self.students_sent} student(s) (skipped {self.students_skipped} missing email), '
            f'{self.faculties_sent} faculty member(s) with Excel attachment (skipped {self.faculties_skipped} missing email).'
        )


def send_allocation_emails(*, department: Department | None = None) -> EmailDispatchResult:
    """
    Send assignment notification emails to allocated students (with assigned faculty details)
    and to faculty members (with an Excel attachment listing their allocated students).
    """
    if department is None and Department.objects.filter(is_active=True).exists():
        raise ValueError('Please select a specific department before sending allocation emails.')

    students_qs = (
        Student.objects.filter(assigned_faculty__isnull=False)
        .select_related('assigned_faculty', 'assigned_faculty__department', 'department')
        .prefetch_related('technologies', 'assigned_faculty__specializations')
        .order_by('enrollment_no')
    )
    if department is not None:
        students_qs = students_qs.filter(department=department)

    assigned_students = list(students_qs)
    result = EmailDispatchResult()
    if not assigned_students:
        return result

    students_by_faculty: dict[int, list[Student]] = defaultdict(list)
    faculties_by_id: dict[int, Faculty] = {}
    for student in assigned_students:
        if student.assigned_faculty_id:
            faculties_by_id[student.assigned_faculty_id] = student.assigned_faculty
            students_by_faculty[student.assigned_faculty_id].append(student)

    from_email = getattr(settings, 'DEFAULT_FROM_EMAIL', 'noreply@gujaratvidyapith.org')

    with get_connection() as connection:
        for student in assigned_students:
            recipient = (student.email or '').strip()
            if not recipient:
                result.students_skipped += 1
                continue

            faculty = student.assigned_faculty
            dept_obj = student.department or department
            context = {
                'student': student,
                'faculty': faculty,
                'department': dept_obj,
            }
            subject = f'[Gujarat Vidyapith] Project Guide Assigned — {student.enrollment_no}'
            text_body = render_to_string('projects/emails/student_allocation.txt', context)
            html_body = render_to_string('projects/emails/student_allocation.html', context)

            msg = EmailMultiAlternatives(
                subject=subject,
                body=text_body,
                from_email=from_email,
                to=[recipient],
                connection=connection,
            )
            msg.attach_alternative(html_body, 'text/html')
            try:
                msg.send()
                result.students_sent += 1
            except Exception as exc:
                result.errors.append(f'Student {student.enrollment_no} ({recipient}): {exc}')

        for faculty_id, fac_students in sorted(
            students_by_faculty.items(),
            key=lambda item: faculties_by_id[item[0]].name,
        ):
            faculty = faculties_by_id[faculty_id]
            recipient = (faculty.email or '').strip()
            if not recipient:
                result.faculties_skipped += 1
                continue

            dept_obj = faculty.department or department
            context = {
                'faculty': faculty,
                'students': fac_students,
                'department': dept_obj,
            }
            subject = f'[Gujarat Vidyapith] Allocated Project Students ({len(fac_students)}) — {faculty.name}'
            text_body = render_to_string('projects/emails/faculty_allocation.txt', context)
            html_body = render_to_string('projects/emails/faculty_allocation.html', context)
            xlsx_bytes = build_allocations_xlsx(fac_students)

            msg = EmailMultiAlternatives(
                subject=subject,
                body=text_body,
                from_email=from_email,
                to=[recipient],
                connection=connection,
            )
            msg.attach_alternative(html_body, 'text/html')
            msg.attach(
                f'{faculty.employee_id}_allocated_students.xlsx',
                xlsx_bytes,
                'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            )
            try:
                msg.send()
                result.faculties_sent += 1
            except Exception as exc:
                result.errors.append(f'Faculty {faculty.employee_id} ({recipient}): {exc}')

    return result
