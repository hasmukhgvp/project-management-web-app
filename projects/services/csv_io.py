import csv
import io

from django.db import transaction
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from projects.models import Department, Faculty, Program, Student
from projects.services.tech_matcher import resolve_technologies


def _resolve_department(raw_value: str, fallback: Department | None = None) -> Department | None:
    cleaned = (raw_value or '').strip()
    if not cleaned:
        return fallback
    dept = (
        Department.objects.filter(code__iexact=cleaned).first()
        or Department.objects.filter(name__iexact=cleaned).first()
    )
    if dept is None:
        dept = Department.objects.create(code=cleaned[:20].upper(), name=cleaned)
    return dept


_HEADER_ALIASES = {
    'student_name': 'name',
    'student_email': 'email',
    'faculty_name': 'name',
    'faculty_email': 'email',
}


def _normalize_header(header: str) -> str:
    key = '_'.join((header or '').strip().lower().split())
    return _HEADER_ALIASES.get(key, key)


def _normalize_row(row: dict[str, str]) -> dict[str, str]:
    return {
        _normalize_header(k): (v or '').strip()
        for k, v in row.items()
        if _normalize_header(k)
    }


def _stringify_cell(value) -> str:
    """Convert an Excel cell value to a clean stripped string without trailing .0."""
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return str(value).strip()
    return str(value).strip()


def _read_csv_rows(file_obj) -> tuple[list[str], list[dict[str, str]]]:
    raw_bytes = file_obj.read()
    text = raw_bytes.decode('utf-8-sig')
    reader = csv.DictReader(io.StringIO(text))
    headers = [_normalize_header(h) for h in (reader.fieldnames or []) if _normalize_header(h)]
    rows = [_normalize_row(row) for row in reader]
    return headers, rows


def _read_excel_rows(file_obj) -> tuple[list[str], list[dict[str, str]]]:
    raw_bytes = file_obj.read()
    wb = load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    try:
        sheet = wb.active
        row_iter = sheet.iter_rows(values_only=True)
        headers: list[str] = []
        for raw_row in row_iter:
            if raw_row and any(_stringify_cell(c) for c in raw_row):
                headers = [_normalize_header(_stringify_cell(h)) for h in raw_row]
                break

        rows: list[dict[str, str]] = []
        for raw_row in row_iter:
            if not raw_row or not any(_stringify_cell(c) for c in raw_row):
                continue
            row_dict = {
                headers[idx]: _stringify_cell(raw_row[idx] if idx < len(raw_row) else '')
                for idx in range(len(headers))
                if headers[idx]
            }
            rows.append(row_dict)
        return [h for h in headers if h], rows
    finally:
        wb.close()


def _read_tabular_rows(file_obj) -> tuple[list[str], list[dict[str, str]]]:
    """Read rows from either an Excel (.xlsx/.xlsm) or CSV file."""
    filename = (getattr(file_obj, 'name', '') or '').lower()
    if filename.endswith('.xls'):
        raise ValueError('Legacy .xls format is not supported. Please save the file as .xlsx or .csv.')
    if filename.endswith(('.xlsx', '.xlsm')):
        return _read_excel_rows(file_obj)
    return _read_csv_rows(file_obj)


@transaction.atomic
def import_faculties_csv(
    file_obj,
    *,
    default_department: Department | None = None,
    enforce_department: Department | None = None,
) -> tuple[int, int, list[str]]:
    """Import or update Faculty records from a CSV or Excel (.xlsx) file."""
    headers, rows = _read_tabular_rows(file_obj)
    required = {'employee_id', 'name'}
    if not required.issubset(set(headers)):
        raise ValueError('File must contain at least "employee_id" and "name" columns.')

    created = 0
    updated = 0
    errors: list[str] = []

    for idx, row in enumerate(rows, start=2):
        emp_id = row.get('employee_id', '')
        name = row.get('name', '')
        if not emp_id or not name:
            errors.append(f'Row {idx}: missing employee_id or name.')
            continue

        is_active_raw = row.get('is_active', 'true').lower()
        is_active = is_active_raw not in {'false', '0', 'no', 'inactive'}
        raw_dept = row.get('department', '')
        if enforce_department is not None:
            if raw_dept and raw_dept.lower() not in {
                enforce_department.code.lower(),
                enforce_department.name.lower(),
            }:
                errors.append(
                    f'Row {idx} ({emp_id}): skipped because department "{raw_dept}" does not match {enforce_department.code}.'
                )
                continue
            dept = enforce_department
        else:
            dept = _resolve_department(raw_dept, fallback=default_department)

        defaults = {
            'name': name,
            'email': row.get('email', ''),
            'designation': row.get('designation') or 'Assistant Professor',
            'is_active': is_active,
        }
        if 'max_students' in row:
            raw_max = row.get('max_students', '')
            if raw_max == '':
                defaults['max_students'] = None
            else:
                try:
                    parsed_max = int(raw_max)
                    if parsed_max < 0:
                        raise ValueError
                    defaults['max_students'] = parsed_max
                except ValueError:
                    errors.append(f'Row {idx} ({emp_id}): invalid max_students "{raw_max}", left blank.')
                    defaults['max_students'] = None
        if dept is not None or 'department' in row:
            defaults['department'] = dept

        faculty, is_created = Faculty.objects.update_or_create(
            employee_id=emp_id,
            defaults=defaults,
        )
        if 'specializations' in row:
            res = resolve_technologies(row.get('specializations', ''), create_missing=True)
            faculty.specializations.set(res.matched)
            for note in res.notes:
                errors.append(f'Row {idx} ({emp_id}): {note}')

        if is_created:
            created += 1
        else:
            updated += 1

    return created, updated, errors


@transaction.atomic
def import_students_csv(
    file_obj,
    *,
    create_missing_techs: bool = False,
    default_department: Department | None = None,
    enforce_department: Department | None = None,
) -> tuple[int, int, list[str]]:
    """Import or update Student records from a CSV or Excel (.xlsx) file with smart tech resolution."""
    headers, rows = _read_tabular_rows(file_obj)
    required = {'enrollment_no', 'name'}
    if not required.issubset(set(headers)):
        raise ValueError('File must contain at least "enrollment_no" and "name" columns.')

    created = 0
    updated = 0
    errors: list[str] = []

    for idx, row in enumerate(rows, start=2):
        enrollment_no = row.get('enrollment_no', '')
        name = row.get('name', '')
        if not enrollment_no or not name:
            errors.append(f'Row {idx}: missing enrollment_no or name.')
            continue

        semester_raw = row.get('semester', '1')
        try:
            semester = max(1, int(semester_raw)) if semester_raw else 1
        except ValueError:
            errors.append(f'Row {idx}: invalid semester "{semester_raw}", defaulting to 1.')
            semester = 1

        raw_techs = row.get('technologies', '')
        prog_code = row.get('program') or 'MCA'
        prog_ref = Program.objects.filter(code__iexact=prog_code).first()
        raw_dept = row.get('department', '')
        if enforce_department is not None:
            if raw_dept and raw_dept.lower() not in {
                enforce_department.code.lower(),
                enforce_department.name.lower(),
            }:
                errors.append(
                    f'Row {idx} ({enrollment_no}): skipped because department "{raw_dept}" does not match {enforce_department.code}.'
                )
                continue
            dept = enforce_department
        else:
            dept = _resolve_department(
                raw_dept,
                fallback=default_department or (prog_ref.department if prog_ref else None),
            )
        defaults = {
            'name': name,
            'email': row.get('email', ''),
            'program': prog_code,
            'program_ref': prog_ref,
            'semester': semester,
            'project_title': row.get('project_title', ''),
            'project_description': row.get('project_description', ''),
            'raw_technologies': raw_techs[:255],
        }
        if dept is not None or 'department' in row:
            defaults['department'] = dept

        student, is_created = Student.objects.update_or_create(
            enrollment_no=enrollment_no,
            defaults=defaults,
        )
        if 'technologies' in row:
            res = resolve_technologies(raw_techs, create_missing=create_missing_techs)
            student.technologies.set(res.matched)
            for note in res.notes:
                errors.append(f'Row {idx} ({enrollment_no}): {note}')
            if res.unmatched:
                errors.append(
                    f'Row {idx} ({enrollment_no}): Unknown technology "{", ".join(res.unmatched)}" '
                    'not in system — left unmatched for random assignment or alias mapping.'
                )

        if is_created:
            created += 1
        else:
            updated += 1

    return created, updated, errors


def _allocation_headers() -> list[str]:
    return [
        'Enrollment No',
        'Student Name',
        'Department',
        'Program',
        'Semester',
        'Student Email',
        'Project Title',
        'Technologies',
        'Assigned Faculty',
        'Faculty Employee ID',
        'Allocation Status',
        'Locked',
    ]


def _allocation_rows(students) -> list[list]:
    rows = []
    for student in students:
        tech_names = '; '.join(t.name for t in student.technologies.all())
        dept_name = student.department.code if student.department else ''
        faculty_name = student.assigned_faculty.name if student.assigned_faculty else ''
        faculty_id = student.assigned_faculty.employee_id if student.assigned_faculty else ''
        rows.append([
            student.enrollment_no,
            student.name,
            dept_name,
            student.program,
            student.semester,
            student.email,
            student.project_title,
            tech_names,
            faculty_name,
            faculty_id,
            student.get_allocation_status_display(),
            'Yes' if student.is_locked else 'No',
        ])
    return rows


def _build_workbook_bytes(sheet_title: str, headers: list[str], rows: list[list]) -> bytes:
    """Create a styled .xlsx workbook in memory and return its bytes."""
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title
    ws.append(headers)

    header_fill = PatternFill(start_color='5B381D', end_color='5B381D', fill_type='solid')
    header_font = Font(bold=True, color='FFFFFF')
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font

    for row in rows:
        ws.append(row)

    ws.freeze_panes = 'A2'
    for col_idx, header in enumerate(headers, start=1):
        max_len = len(str(header))
        for row in rows:
            val_len = len(str(row[col_idx - 1])) if col_idx - 1 < len(row) and row[col_idx - 1] is not None else 0
            if val_len > max_len:
                max_len = val_len
        ws.column_dimensions[get_column_letter(col_idx)].width = min(max_len + 4, 42)

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _build_csv_string(headers: list[str], rows: list[list], *, bom: bool = True) -> str:
    buffer = io.StringIO()
    if bom:
        buffer.write('\ufeff')
    writer = csv.writer(buffer)
    writer.writerow(headers)
    for row in rows:
        writer.writerow(row)
    return buffer.getvalue()


def build_allocations_csv(students) -> str:
    """Serialize student-faculty allocations as a UTF-8 CSV string with BOM."""
    return _build_csv_string(_allocation_headers(), _allocation_rows(students))


def build_allocations_xlsx(students) -> bytes:
    """Serialize student-faculty allocations as an Excel (.xlsx) workbook."""
    return _build_workbook_bytes('Allocations', _allocation_headers(), _allocation_rows(students))


_FACULTY_EXPORT_HEADERS = ['employee_id', 'name', 'department', 'email', 'designation', 'max_students', 'specializations', 'is_active']
_STUDENT_EXPORT_HEADERS = ['enrollment_no', 'name', 'department', 'email', 'program', 'semester', 'project_title', 'project_description', 'technologies']


def _faculty_export_rows(faculties) -> list[list]:
    rows = []
    for faculty in faculties:
        rows.append([
            faculty.employee_id,
            faculty.name,
            faculty.department.code if faculty.department else '',
            faculty.email,
            faculty.designation,
            faculty.max_students if faculty.max_students is not None else '',
            '; '.join(t.name for t in faculty.specializations.all()),
            'true' if faculty.is_active else 'false',
        ])
    return rows


def _student_export_rows(students) -> list[list]:
    rows = []
    for student in students:
        tech_list = '; '.join(t.name for t in student.technologies.all())
        if not tech_list and student.raw_technologies:
            tech_list = student.raw_technologies
        rows.append([
            student.enrollment_no,
            student.name,
            student.department.code if student.department else '',
            student.email,
            student.program,
            student.semester,
            student.project_title,
            student.project_description,
            tech_list,
        ])
    return rows


def build_faculties_export_csv(faculties) -> str:
    """Export faculties in exact re-importable CSV format."""
    return _build_csv_string(_FACULTY_EXPORT_HEADERS, _faculty_export_rows(faculties))


def build_faculties_export_xlsx(faculties) -> bytes:
    """Export faculties in exact re-importable Excel (.xlsx) format."""
    return _build_workbook_bytes('Faculties', _FACULTY_EXPORT_HEADERS, _faculty_export_rows(faculties))


def build_students_export_csv(students) -> str:
    """Export students in exact re-importable CSV format."""
    return _build_csv_string(_STUDENT_EXPORT_HEADERS, _student_export_rows(students))


def build_students_export_xlsx(students) -> bytes:
    """Export students in exact re-importable Excel (.xlsx) format."""
    return _build_workbook_bytes('Students', _STUDENT_EXPORT_HEADERS, _student_export_rows(students))


_FACULTY_SAMPLE_HEADERS = _FACULTY_EXPORT_HEADERS
_FACULTY_SAMPLE_ROWS = [
    ['GV-CS-01', 'Dr. Asha Patel', 'CS', 'asha.patel@gujaratvidyapith.org', 'Professor', 5, 'AI; Machine Learning', 'true'],
    ['GV-CS-02', 'Prof. Rajesh Desai', 'CS', 'rajesh.desai@gujaratvidyapith.org', 'Assistant Professor', '', 'Mobile App; Web Development', 'true'],
]

_STUDENT_SAMPLE_HEADERS = _STUDENT_EXPORT_HEADERS
_STUDENT_SAMPLE_ROWS = [
    ['2026MCA001', 'Kiran Joshi', 'CS', 'kiran@student.gv.org', 'MCA', 4, 'Smart Crop Disease Detector', 'CNN-based leaf diagnosis', 'AI'],
    ['2026MCA002', 'Meera Shah', 'CS', 'meera@student.gv.org', 'MCA', 4, '', '', ''],
]


def build_sample_faculty_csv() -> str:
    return _build_csv_string(_FACULTY_SAMPLE_HEADERS, _FACULTY_SAMPLE_ROWS, bom=False)


def build_sample_faculty_xlsx() -> bytes:
    return _build_workbook_bytes('Faculties', _FACULTY_SAMPLE_HEADERS, _FACULTY_SAMPLE_ROWS)


def build_sample_student_csv() -> str:
    return _build_csv_string(_STUDENT_SAMPLE_HEADERS, _STUDENT_SAMPLE_ROWS, bom=False)


def build_sample_student_xlsx() -> bytes:
    return _build_workbook_bytes('Students', _STUDENT_SAMPLE_HEADERS, _STUDENT_SAMPLE_ROWS)
