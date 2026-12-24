import io

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.admin import UserAdminForm
from accounts.bootstrap import bootstrap_roles_and_admins
from accounts.models import LoginLog, Role
from accounts.services import (
    MAX_FAILED_ATTEMPTS,
    authenticate_user_credentials,
    consume_password_reset,
    create_password_reset,
    ensure_role,
    register_student,
)
from projects.models import AllocationRun, Department, Faculty, Program, Semester, Student, Technology
from projects.services.allocator import run_balanced_allocation
from projects.services.csv_io import (
    build_allocations_csv,
    build_allocations_xlsx,
    build_sample_faculty_xlsx,
    build_sample_student_xlsx,
    import_faculties_csv,
    import_students_csv,
)
from projects.services.notifications import send_allocation_emails
from projects.services.tech_matcher import resolve_technologies, resync_student_raw_technologies


class BalancedAllocationTests(TestCase):
    def setUp(self):
        self.ai = Technology.objects.create(name='AI')
        self.mobile = Technology.objects.create(name='Mobile App')
        self.web = Technology.objects.create(name='Web Development')
        self.data = Technology.objects.create(name='Data Science')

    def _create_faculties(self, count: int, specializations_map=None, active_count=None):
        specializations_map = specializations_map or {}
        faculties = []
        for idx in range(1, count + 1):
            is_active = True if active_count is None else idx <= active_count
            faculty = Faculty.objects.create(
                employee_id=f'F{idx:02d}',
                name=f'Faculty {idx}',
                is_active=is_active,
            )
            if idx in specializations_map:
                faculty.specializations.set(specializations_map[idx])
            faculties.append(faculty)
        return faculties

    def _create_students(self, count: int, tech_fn=None):
        students = []
        for idx in range(1, count + 1):
            student = Student.objects.create(
                enrollment_no=f'ENR{idx:03d}',
                name=f'Student {idx}',
                project_title=f'Project {idx}',
            )
            if tech_fn:
                techs = tech_fn(idx)
                if techs:
                    student.technologies.set(techs)
            students.append(student)
        return students

    def test_strict_equal_balance_30_students_10_faculties_with_10_ai_surge(self):
        faculties = self._create_faculties(
            10,
            specializations_map={
                1: [self.ai],
                2: [self.mobile],
                3: [self.mobile],
                4: [self.web],
                5: [self.web],
                6: [self.data],
                7: [self.data],
                8: [self.mobile, self.web],
                9: [self.web],
                10: [self.data],
            },
        )
        self._create_students(
            30,
            tech_fn=lambda i: (
                [self.ai] if i <= 10
                else [self.mobile] if i <= 18
                else [self.web] if i <= 25
                else []
            ),
        )

        result = run_balanced_allocation(mode=AllocationRun.Mode.UNASSIGNED_ONLY, seed=42)

        self.assertEqual(result.assigned_count, 30)
        counts = [f.assigned_students.count() for f in faculties]
        self.assertEqual(counts, [3] * 10)

        ai_faculty = faculties[0]
        self.assertEqual(ai_faculty.assigned_students.count(), 3)
        for student in ai_faculty.assigned_students.all():
            self.assertIn(self.ai, student.technologies.all())
            self.assertEqual(student.allocation_status, Student.AllocationStatus.MATCHED)

    def test_uneven_split_32_students_10_faculties(self):
        faculties = self._create_faculties(10)
        self._create_students(32)

        run_balanced_allocation(seed=7)

        counts = sorted(f.assigned_students.count() for f in faculties)
        self.assertEqual(counts, [3] * 8 + [4] * 2)
        self.assertEqual(
            Student.objects.filter(allocation_status=Student.AllocationStatus.RANDOM_FALLBACK).count(),
            32,
        )

    def test_undefined_subjects_distributed_randomly_and_evenly(self):
        faculties = self._create_faculties(5, specializations_map={1: [self.ai]})
        self._create_students(20, tech_fn=lambda _: [])

        result = run_balanced_allocation(seed=99)

        self.assertEqual(result.matched_count, 0)
        self.assertEqual(result.fallback_count, 20)
        self.assertEqual([f.assigned_students.count() for f in faculties], [4] * 5)

    def test_locked_assignments_preserved_on_reset_unlocked(self):
        faculties = self._create_faculties(4, specializations_map={1: [self.ai]})
        students = self._create_students(12, tech_fn=lambda _: [self.ai])

        locked_student = students[0]
        locked_student.assigned_faculty = faculties[0]
        locked_student.allocation_status = Student.AllocationStatus.MANUAL
        locked_student.is_locked = True
        locked_student.save()

        run_balanced_allocation(mode=AllocationRun.Mode.RESET_UNLOCKED, seed=123)

        locked_student.refresh_from_db()
        self.assertEqual(locked_student.assigned_faculty, faculties[0])
        self.assertEqual(locked_student.allocation_status, Student.AllocationStatus.MANUAL)
        self.assertEqual([f.assigned_students.count() for f in faculties], [3, 3, 3, 3])

    def test_inactive_faculties_excluded_and_error_when_none_active(self):
        faculties = self._create_faculties(3, active_count=2)
        self._create_students(6)

        run_balanced_allocation(seed=5)
        self.assertEqual(faculties[0].assigned_students.count(), 3)
        self.assertEqual(faculties[1].assigned_students.count(), 3)
        self.assertEqual(faculties[2].assigned_students.count(), 0)

        Faculty.objects.update(is_active=False)
        with self.assertRaises(ValueError):
            run_balanced_allocation()

    def test_faculty_max_students_higher_ceiling_sets_exact_limit_then_balances_rest(self):
        """30 students, 10 faculties, F1 max_students=5 -> F1 gets 5 (AI matched first), remaining 25 split across 9."""
        faculties = self._create_faculties(
            10,
            specializations_map={1: [self.ai], 2: [self.web], 3: [self.mobile]},
        )
        faculties[0].max_students = 5
        faculties[0].save()

        self._create_students(30, tech_fn=lambda i: [self.ai] if i <= 3 else [self.web] if i <= 15 else [])

        result = run_balanced_allocation(seed=11)
        self.assertEqual(result.assigned_count, 30)
        self.assertEqual(result.unassigned_count, 0)
        self.assertEqual(faculties[0].assigned_students.count(), 5)
        # All 3 AI students matched to F1 first
        self.assertEqual(
            faculties[0].assigned_students.filter(allocation_status=Student.AllocationStatus.MATCHED).count(),
            3,
        )
        other_counts = sorted(f.assigned_students.count() for f in faculties[1:])
        self.assertEqual(sum(other_counts), 25)
        self.assertEqual(other_counts, [2] * 2 + [3] * 7)

    def test_faculty_max_students_lower_and_zero_ceiling(self):
        """Lower ceiling (2) and zero ceiling (0) cap those faculties and spread remaining evenly."""
        faculties = self._create_faculties(5)
        faculties[0].max_students = 2
        faculties[0].save()
        faculties[1].max_students = 0
        faculties[1].save()
        self._create_students(14)

        run_balanced_allocation(seed=22)
        self.assertEqual(faculties[0].assigned_students.count(), 2)
        self.assertEqual(faculties[1].assigned_students.count(), 0)
        other_counts = sorted(f.assigned_students.count() for f in faculties[2:])
        self.assertEqual(other_counts, [4, 4, 4])

    def test_all_faculties_capped_below_student_count_leaves_overflow_unassigned(self):
        """20 students across 5 faculties all capped at 3 -> 15 assigned, 5 left unassigned with warning."""
        faculties = self._create_faculties(5)
        for f in faculties:
            f.max_students = 3
            f.save()
        self._create_students(20)

        result = run_balanced_allocation(seed=33)
        self.assertEqual(result.assigned_count, 15)
        self.assertEqual(result.unassigned_count, 5)
        self.assertIn('Warning: 5 student(s) remained unassigned', result.message)
        self.assertEqual([f.assigned_students.count() for f in faculties], [3] * 5)
        self.assertEqual(Student.objects.filter(assigned_faculty__isnull=True).count(), 5)

    def test_multi_department_allocation_isolation(self):
        """Allocating one department assigns only its students to its own faculties."""
        cs = Department.objects.create(code='CS', name='Computer Science')
        math = Department.objects.create(code='MATH', name='Mathematics')

        f_cs = Faculty.objects.create(employee_id='CS01', name='CS Prof', department=cs, is_active=True)
        f_math = Faculty.objects.create(employee_id='M01', name='Math Prof', department=math, is_active=True)

        s_cs = Student.objects.create(enrollment_no='CS100', name='CS Student', department=cs)
        s_math = Student.objects.create(enrollment_no='M100', name='Math Student', department=math)

        result = run_balanced_allocation(department=cs, seed=1)
        self.assertEqual(result.assigned_count, 1)

        s_cs.refresh_from_db()
        s_math.refresh_from_db()
        self.assertEqual(s_cs.assigned_faculty, f_cs)
        self.assertIsNone(s_math.assigned_faculty)
        self.assertEqual(f_math.assigned_students.count(), 0)

        # Cross-department allocation without specifying department is blocked
        with self.assertRaises(ValueError):
            run_balanced_allocation(department=None)


class CSVServicesTests(TestCase):
    def test_import_faculties_and_students_with_blank_technologies_and_export(self):
        faculty_csv = (
            'employee_id,name,email,designation,max_students,specializations,is_active\n'
            'GV-01,Dr. Asha,asha@gv.org,Professor,5,"AI; Data Science",true\n'
            'GV-02,Prof. Raj,raj@gv.org,Assistant Professor,,Mobile App,true\n'
        ).encode('utf-8')
        created, updated, errors = import_faculties_csv(io.BytesIO(faculty_csv))
        self.assertEqual((created, updated, errors), (2, 0, []))
        self.assertEqual(Faculty.objects.get(employee_id='GV-01').max_students, 5)
        self.assertIsNone(Faculty.objects.get(employee_id='GV-02').max_students)
        self.assertEqual(Faculty.objects.count(), 2)
        self.assertEqual(Technology.objects.count(), 3)

        student_csv = (
            'enrollment_no,name,email,program,semester,project_title,project_description,technologies\n'
            'S001,Kiran,kiran@gv.org,MCA,4,AI Bot,Chatbot,AI\n'
            'S002,Meera,meera@gv.org,MCA,4,,,\n'
        ).encode('utf-8')
        s_created, s_updated, s_errors = import_students_csv(io.BytesIO(student_csv))
        self.assertEqual((s_created, s_updated, s_errors), (2, 0, []))
        self.assertEqual(Student.objects.get(enrollment_no='S001').technologies.count(), 1)
        self.assertEqual(Student.objects.get(enrollment_no='S002').technologies.count(), 0)

        run_balanced_allocation(seed=1)
        csv_output = build_allocations_csv(
            Student.objects.select_related('assigned_faculty').prefetch_related('technologies')
        )
        self.assertIn('S001', csv_output)
        self.assertIn('S002', csv_output)
        self.assertIn('Dr. Asha', csv_output)

    def test_smart_tech_matching_case_alias_spelling_and_unknown(self):
        ai = Technology.objects.create(
            name='AI',
            aliases='Artificial Intelligence, Machine Learning, ML',
        )
        mobile = Technology.objects.create(
            name='Mobile App',
            aliases='Flutter, Android, Mobile Application',
        )
        cyber = Technology.objects.create(
            name='Cybersecurity',
            aliases='Cyber Security',
        )
        f_ai = Faculty.objects.create(employee_id='F1', name='AI Prof', is_active=True)
        f_ai.specializations.add(ai)
        f_mob = Faculty.objects.create(employee_id='F2', name='Mobile Prof', is_active=True)
        f_mob.specializations.add(mobile)

        student_csv = (
            'enrollment_no,name,technologies\n'
            'ST01,Case Diff,a.i.\n'
            'ST02,Typo AI,Artifical Inteligence\n'
            'ST03,Alias Flutter,flutter\n'
            'ST04,Typo Cyber,Cyber Secrity\n'
            'ST05,Unknown Tech,Quantum Computing\n'
            'ST06,Short Acronym,UI\n'
        ).encode('utf-8')

        created, _, notices = import_students_csv(io.BytesIO(student_csv), create_missing_techs=False)
        self.assertEqual(created, 6)
        # No orphan Technology created for typos, aliases, or unknown techs
        self.assertEqual(Technology.objects.count(), 3)

        self.assertEqual(list(Student.objects.get(enrollment_no='ST01').technologies.all()), [ai])
        self.assertEqual(list(Student.objects.get(enrollment_no='ST02').technologies.all()), [ai])
        self.assertEqual(list(Student.objects.get(enrollment_no='ST03').technologies.all()), [mobile])
        self.assertEqual(list(Student.objects.get(enrollment_no='ST04').technologies.all()), [cyber])
        # Unknown and short non-matching acronym stay unmatched (and UI never fuzzy-matches AI)
        st05 = Student.objects.get(enrollment_no='ST05')
        st06 = Student.objects.get(enrollment_no='ST06')
        self.assertEqual(st05.technologies.count(), 0)
        self.assertEqual(st05.raw_technologies, 'Quantum Computing')
        self.assertEqual(st06.technologies.count(), 0)
        self.assertTrue(any('Unknown technology' in n for n in notices))

        # Verify allocator assigns all 6 evenly (3 each), matching ST01/ST02/ST03 to specialized faculties
        run_balanced_allocation(seed=10)
        self.assertEqual(f_ai.assigned_students.count(), 3)
        self.assertEqual(f_mob.assigned_students.count(), 3)
        self.assertEqual(Student.objects.get(enrollment_no='ST05').allocation_status, Student.AllocationStatus.RANDOM_FALLBACK)

        # If coordinator later adds "Quantum Computing" as an alias to AI and resyncs, ST05 gets linked
        ai.aliases = f'{ai.aliases}, Quantum Computing'
        ai.save()
        updated_students, linked_tags = resync_student_raw_technologies()
        self.assertEqual((updated_students, linked_tags), (1, 1))
        self.assertEqual(list(Student.objects.get(enrollment_no='ST05').technologies.all()), [ai])

        # Short tokens <= 3 chars never fuzzy-match
        self.assertEqual(resolve_technologies('BI').matched, [])

    def test_excel_xlsx_import_and_export(self):
        from openpyxl import Workbook, load_workbook

        # Build an .xlsx faculty workbook
        f_wb = Workbook()
        f_ws = f_wb.active
        f_ws.append(['employee_id', 'name', 'email', 'designation', 'specializations', 'is_active'])
        f_ws.append(['GV-XL-1', 'Dr. Excel AI', 'xl1@gv.org', 'Professor', 'AI', True])
        f_buf = io.BytesIO()
        f_wb.save(f_buf)
        f_buf.seek(0)
        f_upload = SimpleUploadedFile('faculties.xlsx', f_buf.read(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

        f_created, f_updated, f_errors = import_faculties_csv(f_upload)
        self.assertEqual((f_created, f_updated, f_errors), (1, 0, []))

        # Build an .xlsx student workbook with numeric enrollment number and float semester
        s_wb = Workbook()
        s_ws = s_wb.active
        s_ws.append(['enrollment_no', 'name', 'program', 'semester', 'project_title', 'technologies'])
        s_ws.append([202600777, 'Excel Student 1', 'MCA', 4.0, 'Vision App', 'ai'])
        s_ws.append(['202600778', 'Excel Student 2', 'MCA', 4, '', ''])
        s_buf = io.BytesIO()
        s_wb.save(s_buf)
        s_buf.seek(0)
        s_upload = SimpleUploadedFile('students.xlsx', s_buf.read(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

        s_created, s_updated, _ = import_students_csv(s_upload)
        self.assertEqual((s_created, s_updated), (2, 0))
        st1 = Student.objects.get(enrollment_no='202600777')
        self.assertEqual(st1.semester, 4)
        self.assertEqual([t.name for t in st1.technologies.all()], ['AI'])

        run_balanced_allocation(seed=1)
        xlsx_bytes = build_allocations_xlsx(
            Student.objects.select_related('assigned_faculty').prefetch_related('technologies')
        )
        out_wb = load_workbook(io.BytesIO(xlsx_bytes))
        out_rows = list(out_wb.active.iter_rows(values_only=True))
        self.assertEqual(out_rows[0][0], 'Enrollment No')
        self.assertEqual(out_rows[1][0], '202600777')
        self.assertEqual(out_rows[1][8], 'Dr. Excel AI')

        # Sample Excel builders produce valid workbooks
        self.assertTrue(load_workbook(io.BytesIO(build_sample_faculty_xlsx())).active.max_row >= 2)
        self.assertTrue(load_workbook(io.BytesIO(build_sample_student_xlsx())).active.max_row >= 2)

    def test_export_faculties_and_students_roundtrip_reimport(self):
        User = get_user_model()
        admin_role = ensure_role('Administrator')
        admin = User.objects.create_superuser(
            username='expadmin',
            email='expadmin@gujaratvidyapith.org',
            password='pw123456',
            role=admin_role,
        )
        cs = Department.objects.create(code='CS', name='Computer Science')
        ai = Technology.objects.create(name='AI')
        f = Faculty.objects.create(
            employee_id='GV-R1',
            name='Dr. Roundtrip',
            department=cs,
            email='rt@gujaratvidyapith.org',
            designation='Professor',
            max_students=4,
            is_active=True,
        )
        f.specializations.add(ai)
        s = Student.objects.create(
            enrollment_no='2026RT01',
            name='Roundtrip Student',
            department=cs,
            email='rts@gujaratvidyapith.org',
            program='MCA',
            semester=4,
            project_title='Roundtrip AI',
            project_description='Full description',
        )
        s.technologies.add(ai)

        self.client.force_login(admin)

        # Export faculties as Excel and CSV, delete Faculty, then re-import
        fac_xlsx_resp = self.client.get(reverse('projects:export_faculties_xlsx'))
        fac_csv_resp = self.client.get(reverse('projects:export_faculties_csv'))
        self.assertEqual(fac_xlsx_resp.status_code, 200)
        self.assertEqual(fac_csv_resp.status_code, 200)

        Faculty.objects.all().delete()
        f_upload = SimpleUploadedFile('fac_export.xlsx', fac_xlsx_resp.content, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        self.assertEqual(import_faculties_csv(f_upload)[:2], (1, 0))
        re_f = Faculty.objects.get(employee_id='GV-R1')
        self.assertEqual(re_f.department, cs)
        self.assertEqual(re_f.max_students, 4)
        self.assertEqual(list(re_f.specializations.all()), [ai])

        # Re-import exported CSV too (updates cleanly)
        f_csv_upload = SimpleUploadedFile('fac_export.csv', fac_csv_resp.content, content_type='text/csv')
        self.assertEqual(import_faculties_csv(f_csv_upload)[:2], (0, 1))

        # Export students as Excel and CSV, delete Student, then re-import
        stu_xlsx_resp = self.client.get(reverse('projects:export_students_xlsx'))
        stu_csv_resp = self.client.get(reverse('projects:export_students_csv'))
        self.assertEqual(stu_xlsx_resp.status_code, 200)
        self.assertEqual(stu_csv_resp.status_code, 200)

        Student.objects.all().delete()
        s_upload = SimpleUploadedFile('stu_export.xlsx', stu_xlsx_resp.content, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        self.assertEqual(import_students_csv(s_upload)[:2], (1, 0))
        re_s = Student.objects.get(enrollment_no='2026RT01')
        self.assertEqual(re_s.department, cs)
        self.assertEqual(re_s.project_description, 'Full description')
        self.assertEqual(list(re_s.technologies.all()), [ai])

        # Re-import exported allocations Excel (friendly headers) also works cleanly
        alloc_xlsx = self.client.get(reverse('projects:export_allocations_xlsx')).content
        Student.objects.all().delete()
        alloc_upload = SimpleUploadedFile('alloc_export.xlsx', alloc_xlsx, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        self.assertEqual(import_students_csv(alloc_upload)[:2], (1, 0))
        self.assertEqual(Student.objects.get(enrollment_no='2026RT01').email, 'rts@gujaratvidyapith.org')


class GVPAuthAndRBACTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.admin_role = ensure_role('Administrator')
        self.faculty_role = ensure_role('Faculty')
        self.student_role = ensure_role('Student')

        self.admin_user = User.objects.create_superuser(
            username='coord',
            email='coord@gujaratvidyapith.org',
            password='secret123',
            full_name='Coordinator',
            role=self.admin_role,
        )
        self.faculty_user = User.objects.create_user(
            username='gv-f01',
            email='f01@gujaratvidyapith.org',
            password='secret123',
            full_name='Dr. Patel',
            role=self.faculty_role,
        )
        self.ai = Technology.objects.create(name='AI')
        self.faculty = Faculty.objects.create(
            user=self.faculty_user,
            employee_id='F01',
            name='Dr. Patel',
            email='f01@gujaratvidyapith.org',
            is_active=True,
        )
        self.faculty.specializations.add(self.ai)

    def test_bcrypt_login_by_email_and_account_lockout(self):
        user = authenticate_user_credentials('coord@gujaratvidyapith.org', 'secret123')
        self.assertEqual(user, self.admin_user)
        self.assertTrue(LoginLog.objects.filter(username='coord', status='success').exists())

        for _ in range(MAX_FAILED_ATTEMPTS):
            self.assertIsNone(authenticate_user_credentials('coord', 'wrong-pw'))

        self.admin_user.refresh_from_db()
        self.assertTrue(self.admin_user.account_locked)
        # Even valid password is rejected once locked
        self.assertIsNone(authenticate_user_credentials('coord', 'secret123'))

    @override_settings(ENABLE_STUDENT_REGISTRATION=True)
    def test_student_registration_links_existing_student_and_enforces_rbac(self):
        prog = Program.objects.create(code='MCA', name='Master of Computer Applications', total_semesters=4)
        Semester.objects.create(program=prog, number=4, label='Semester 4 (Project)', is_active=True)

        # Registration GET displays admin-added programme & semester
        reg_page = self.client.get(reverse('accounts:register'))
        self.assertEqual(reg_page.status_code, 200)
        self.assertContains(reg_page, 'MCA · Master of Computer Applications')
        self.assertContains(reg_page, 'Semester 4 (Project)')

        pre_imported = Student.objects.create(
            enrollment_no='202601234',
            name='Pre Imported',
        )
        # Rejects inactive/unlisted semester when explicit semesters exist
        bad_user, bad_err = register_student(
            email='202601234@gujaratvidyapith.org',
            password='password123',
            confirm_password='password123',
            full_name='Pre Imported',
            program_id=prog.id,
            semester=1,
        )
        self.assertIsNone(bad_user)
        self.assertIn('not open', bad_err)

        user, err = register_student(
            email='202601234@gujaratvidyapith.org',
            password='password123',
            confirm_password='password123',
            full_name='Pre Imported',
            program_id=prog.id,
            semester=4,
        )
        self.assertIsNone(err)
        self.assertEqual(user.username, '202601234')
        pre_imported.refresh_from_db()
        self.assertEqual(pre_imported.user, user)
        self.assertEqual(pre_imported.program_ref, prog)

        # Student cannot access coordinator allocation panel
        self.client.force_login(user)
        resp = self.client.get(reverse('projects:allocation_panel'))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(self.client.get(reverse('projects:dashboard')).status_code, 200)
        self.assertEqual(self.client.get(reverse('projects:student_self_project')).status_code, 200)

    @override_settings(ENABLE_STUDENT_REGISTRATION=True)
    def test_admin_can_add_programme_and_semester_for_registration(self):
        self.client.force_login(self.admin_user)
        resp = self.client.post(
            reverse('projects:program_list'),
            {
                'action': 'create_program',
                'code': 'MScIT',
                'name': 'M.Sc. Information Technology',
                'total_semesters': 4,
                'is_active': 'on',
                'auto_create_semesters': 'on',
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        prog = Program.objects.get(code='MScIT')
        self.assertEqual(prog.semesters.count(), 4)

        self.client.logout()
        reg_page = self.client.get(reverse('accounts:register'))
        self.assertContains(reg_page, 'MScIT · M.Sc. Information Technology')

    def test_env_bootstrap_creates_roles_and_admin_without_dummy_data(self):
        with self.settings(
            GVP_ADMIN_EMAILS=('envadmin@gujaratvidyapith.org',),
            GVP_ADMIN_PASSWORD='EnvPassword123!',
        ):
            bootstrap_roles_and_admins()

        User = get_user_model()
        admin = User.objects.get(email='envadmin@gujaratvidyapith.org')
        self.assertTrue(admin.is_superuser)
        self.assertEqual(admin.role.name, 'Administrator')
        self.assertIsNotNone(authenticate_user_credentials('envadmin@gujaratvidyapith.org', 'EnvPassword123!'))
        self.assertEqual(Role.objects.count(), 6)
        # No dummy academic data created
        self.assertEqual(Department.objects.count(), 0)
        self.assertEqual(Program.objects.count(), 0)

    def test_student_registration_hidden_and_disabled_by_default(self):
        with self.settings(ENABLE_STUDENT_REGISTRATION=False):
            login_resp = self.client.get(reverse('accounts:login'))
            self.assertEqual(login_resp.status_code, 200)
            self.assertNotContains(login_resp, 'Register here')

            reg_resp = self.client.get(reverse('accounts:register'))
            self.assertEqual(reg_resp.status_code, 302)
            self.assertIn('/accounts/login/', reg_resp.url)

    def test_strict_department_separation_prevents_cross_department_manual_assign(self):
        cs = Department.objects.create(code='CS', name='Computer Science')
        math = Department.objects.create(code='MATH', name='Mathematics')
        f_math = Faculty.objects.create(employee_id='M01', name='Math Prof', department=math, is_active=True)
        s_cs = Student.objects.create(enrollment_no='CS01', name='CS Student', department=cs)

        self.client.force_login(self.admin_user)
        self.client.post(
            reverse('projects:student_quick_assign', args=[s_cs.pk]),
            {'faculty_id': str(f_math.pk)},
        )
        s_cs.refresh_from_db()
        self.assertIsNone(s_cs.assigned_faculty)

    def test_send_allocation_emails_students_and_faculty_excel_attachments(self):
        from openpyxl import load_workbook

        cs = Department.objects.create(code='CS', name='Computer Science')
        math = Department.objects.create(code='MATH', name='Mathematics')

        f_cs = Faculty.objects.create(
            employee_id='GV-CS-01',
            name='Dr. CS Guide',
            email='csguide@gujaratvidyapith.org',
            department=cs,
            is_active=True,
        )
        f_cs.specializations.add(self.ai)

        f_math = Faculty.objects.create(
            employee_id='GV-M-01',
            name='Dr. Math Guide',
            email='mathguide@gujaratvidyapith.org',
            department=math,
            is_active=True,
        )

        s1 = Student.objects.create(
            enrollment_no='2026CS01',
            name='Student One',
            email='s1@gujaratvidyapith.org',
            department=cs,
            program='MCA',
            semester=4,
            project_title='AI Classifier',
            assigned_faculty=f_cs,
            allocation_status=Student.AllocationStatus.MATCHED,
        )
        s1.technologies.add(self.ai)
        # Student without email should be skipped gracefully
        Student.objects.create(
            enrollment_no='2026CS02',
            name='Student No Email',
            email='',
            department=cs,
            assigned_faculty=f_cs,
            allocation_status=Student.AllocationStatus.RANDOM_FALLBACK,
        )
        # Student in another department must NOT receive email when emailing CS
        Student.objects.create(
            enrollment_no='2026M01',
            name='Math Student',
            email='m1@gujaratvidyapith.org',
            department=math,
            assigned_faculty=f_math,
            allocation_status=Student.AllocationStatus.RANDOM_FALLBACK,
        )

        self.client.force_login(self.admin_user)
        resp = self.client.post(
            reverse('projects:send_allocation_emails'),
            {'dept': str(cs.id)},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)

        # 1 student email + 1 faculty email (with .xlsx attachment)
        self.assertEqual(len(mail.outbox), 2)

        student_msg = next(m for m in mail.outbox if m.to == ['s1@gujaratvidyapith.org'])
        self.assertIn('Dr. CS Guide', student_msg.body)
        self.assertIn('csguide@gujaratvidyapith.org', student_msg.body)
        self.assertEqual(len(student_msg.alternatives), 1)
        self.assertIn('Dr. CS Guide', student_msg.alternatives[0][0])

        faculty_msg = next(m for m in mail.outbox if m.to == ['csguide@gujaratvidyapith.org'])
        self.assertEqual(len(faculty_msg.attachments), 1)
        filename, content, mimetype = faculty_msg.attachments[0]
        self.assertEqual(filename, 'GV-CS-01_allocated_students.xlsx')
        self.assertIn('spreadsheetml', mimetype)

        wb = load_workbook(io.BytesIO(content))
        rows = list(wb.active.iter_rows(values_only=True))
        # Header + 2 CS students assigned to Dr. CS Guide (Math student excluded!)
        self.assertEqual(len(rows), 3)
        enrolled_in_xlsx = {rows[1][0], rows[2][0]}
        self.assertEqual(enrolled_in_xlsx, {'2026CS01', '2026CS02'})

        # Direct service call returns exact skipped/sent counts
        mail.outbox.clear()
        dispatch = send_allocation_emails(department=cs)
        self.assertEqual(dispatch.students_sent, 1)
        self.assertEqual(dispatch.students_skipped, 1)
        self.assertEqual(dispatch.faculties_sent, 1)
        self.assertEqual(dispatch.faculties_skipped, 0)

    def test_admin_creates_hod_and_enforces_strict_department_scoping(self):
        cs = Department.objects.create(code='CS', name='Computer Science')
        math = Department.objects.create(code='MATH', name='Mathematics')
        hod_role = ensure_role('HOD')

        f_cs = Faculty.objects.create(employee_id='CS-F1', name='CS Faculty', department=cs, is_active=True)
        f_math = Faculty.objects.create(employee_id='M-F1', name='Math Faculty', department=math, is_active=True)
        s_cs = Student.objects.create(enrollment_no='CS001', name='CS Student', department=cs)
        s_math = Student.objects.create(enrollment_no='M001', name='Math Student', department=math)

        self.client.force_login(self.admin_user)
        # Missing department for HOD fails validation
        bad_resp = self.client.post(
            reverse('accounts:user_create'),
            {
                'username': 'hod.cs',
                'full_name': 'HOD CS',
                'email': 'hod.cs@gujaratvidyapith.org',
                'password': 'hodpassword123',
                'role': str(hod_role.id),
                'department': '',
                'is_active': 'on',
            },
        )
        self.assertEqual(bad_resp.status_code, 200)
        self.assertFalse(get_user_model().objects.filter(username='hod.cs').exists())

        # Valid HOD creation with welcome email and linked faculty profile
        mail.outbox.clear()
        ok_resp = self.client.post(
            reverse('accounts:user_create'),
            {
                'username': 'hod.cs',
                'full_name': 'HOD CS',
                'email': 'hod.cs@gujaratvidyapith.org',
                'password': 'hodpassword123',
                'role': str(hod_role.id),
                'department': str(cs.id),
                'faculty_profile': str(f_cs.id),
                'is_active': 'on',
                'send_welcome_email': 'on',
            },
            follow=True,
        )
        self.assertEqual(ok_resp.status_code, 200)
        hod_user = get_user_model().objects.get(username='hod.cs')
        self.assertEqual(hod_user.department, cs)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('hodpassword123', mail.outbox[0].body)
        self.assertIsNotNone(authenticate_user_credentials('hod.cs@gujaratvidyapith.org', 'hodpassword123'))

        # Sign in as HOD of CS
        self.client.force_login(hod_user)
        # Cannot access admin-only user list or department management
        self.assertEqual(self.client.get(reverse('accounts:user_list')).status_code, 302)
        self.assertEqual(self.client.get(reverse('projects:department_list')).status_code, 302)

        # Student list only shows CS student, never Math student
        st_resp = self.client.get(reverse('projects:student_list'))
        self.assertContains(st_resp, 'CS Student')
        self.assertNotContains(st_resp, 'Math Student')

        # Attempting to edit/assign Math student or Math faculty returns 403
        self.assertEqual(self.client.get(reverse('projects:student_edit', args=[s_math.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse('projects:faculty_edit', args=[f_math.pk])).status_code, 403)

        # HOD runs allocation -> only CS student is assigned; Math student stays unassigned
        self.client.post(reverse('projects:allocation_panel'), {'mode': 'unassigned_only'})
        s_cs.refresh_from_db()
        s_math.refresh_from_db()
        self.assertEqual(s_cs.assigned_faculty, f_cs)
        self.assertIsNone(s_math.assigned_faculty)

        # HOD CSV import skips rows belonging to another department
        csv_upload = SimpleUploadedFile(
            'students.csv',
            b'enrollment_no,name,department\nCS002,CS Two,CS\nM002,Math Two,MATH\n',
            content_type='text/csv',
        )
        self.client.post(reverse('projects:student_import'), {'csv_file': csv_upload, 'default_department': str(cs.id)})
        self.assertTrue(Student.objects.filter(enrollment_no='CS002', department=cs).exists())
        self.assertFalse(Student.objects.filter(enrollment_no='M002').exists())

        # HOD with faculty profile can switch view to Faculty
        self.client.post(reverse('accounts:switch_view'), {'active_view': 'Faculty'})
        self.assertContains(self.client.get(reverse('projects:dashboard')), 'CS Student')

    def test_hod_can_change_password_after_login(self):
        cs = Department.objects.create(code='CS', name='Computer Science')
        hod_role = ensure_role('HOD')
        hod = get_user_model().objects.create_user(
            username='hod.cs',
            email='hod.cs@gujaratvidyapith.org',
            password='initialPassword1',
            full_name='HOD CS',
            role=hod_role,
            department=cs,
        )

        # Sign in via login view with initial password
        login_resp = self.client.post(
            reverse('accounts:login'),
            {'username': 'hod.cs@gujaratvidyapith.org', 'password': 'initialPassword1'},
            follow=True,
        )
        self.assertEqual(login_resp.status_code, 200)

        # Change password on Profile & Password page
        pw_resp = self.client.post(
            reverse('accounts:profile'),
            {
                'action': 'change_password',
                'current_password': 'initialPassword1',
                'new_password': 'brandNewPassword9',
                'confirm_password': 'brandNewPassword9',
            },
            follow=True,
        )
        self.assertEqual(pw_resp.status_code, 200)
        self.assertContains(pw_resp, 'Your password has been updated.')
        # Remains authenticated after password change
        self.assertEqual(self.client.get(reverse('projects:dashboard')).status_code, 200)

        # Sign out and verify old password fails while new password works
        self.client.post(reverse('accounts:logout'))
        self.assertIsNone(authenticate_user_credentials('hod.cs@gujaratvidyapith.org', 'initialPassword1'))
        self.assertEqual(authenticate_user_credentials('hod.cs@gujaratvidyapith.org', 'brandNewPassword9'), hod)

    def test_dean_role_has_cross_department_access_without_admin_only_pages(self):
        cs = Department.objects.create(code='CS', name='Computer Science')
        math = Department.objects.create(code='MATH', name='Mathematics')
        dean_role = ensure_role('Dean')

        f_cs = Faculty.objects.create(employee_id='CS-F1', name='CS Faculty', department=cs, is_active=True)
        Student.objects.create(enrollment_no='CS001', name='CS Student', department=cs)
        Student.objects.create(enrollment_no='M001', name='Math Student', department=math)

        # Admin creates Dean without requiring a specific department
        self.client.force_login(self.admin_user)
        resp = self.client.post(
            reverse('accounts:user_create'),
            {
                'username': 'dean.gvp',
                'full_name': 'Dean Faculty of Science',
                'email': 'dean@gujaratvidyapith.org',
                'password': 'deanpassword123',
                'role': str(dean_role.id),
                'department': '',
                'faculty_profile': str(f_cs.id),
                'is_active': 'on',
            },
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        dean_user = get_user_model().objects.get(username='dean.gvp')

        self.client.force_login(dean_user)
        # Dean sees students across all departments and can filter by department
        st_resp = self.client.get(reverse('projects:student_list'))
        self.assertContains(st_resp, 'CS Student')
        self.assertContains(st_resp, 'Math Student')

        # Dean cannot access Admin-only Users or Department CRUD pages
        self.assertEqual(self.client.get(reverse('accounts:user_list')).status_code, 302)
        self.assertEqual(self.client.get(reverse('projects:department_list')).status_code, 302)

        # Dean can run allocation for CS department
        self.client.post(reverse('projects:allocation_panel'), {'dept': str(cs.id), 'mode': 'unassigned_only'})
        self.assertEqual(Student.objects.get(enrollment_no='CS001').assigned_faculty, f_cs)

        # Dean with linked faculty profile can switch to Faculty view
        self.client.post(reverse('accounts:switch_view'), {'active_view': 'Faculty'})
        self.assertContains(self.client.get(reverse('projects:dashboard')), 'CS Student')

    def test_admin_hod_and_dean_can_set_faculty_max_students_with_scoping(self):
        cs = Department.objects.create(code='CS', name='Computer Science')
        math = Department.objects.create(code='MATH', name='Mathematics')
        hod_role = ensure_role('HOD')
        dean_role = ensure_role('Dean')

        f_cs = Faculty.objects.create(employee_id='CS-F1', name='CS Faculty', department=cs, is_active=True)
        f_math = Faculty.objects.create(employee_id='M-F1', name='Math Faculty', department=math, is_active=True)

        User = get_user_model()
        hod = User.objects.create_user(
            username='hod.cs',
            email='hod.cs@gujaratvidyapith.org',
            password='pw123456',
            role=hod_role,
            department=cs,
        )
        dean = User.objects.create_user(
            username='dean.gvp',
            email='dean@gujaratvidyapith.org',
            password='pw123456',
            role=dean_role,
        )

        # Admin can set max_students on any faculty
        self.client.force_login(self.admin_user)
        self.client.post(reverse('projects:faculty_set_max_students', args=[f_math.pk]), {'max_students': '4'})
        f_math.refresh_from_db()
        self.assertEqual(f_math.max_students, 4)

        # HOD can set max_students on CS faculty, but gets 403 on Math faculty
        self.client.force_login(hod)
        self.client.post(reverse('projects:faculty_set_max_students', args=[f_cs.pk]), {'max_students': '6'})
        f_cs.refresh_from_db()
        self.assertEqual(f_cs.max_students, 6)
        self.assertEqual(
            self.client.post(reverse('projects:faculty_set_max_students', args=[f_math.pk]), {'max_students': '1'}).status_code,
            403,
        )

        # Dean can clear/update max_students across departments
        self.client.force_login(dean)
        self.client.post(reverse('projects:faculty_set_max_students', args=[f_math.pk]), {'max_students': ''})
        f_math.refresh_from_db()
        self.assertIsNone(f_math.max_students)

    def test_clear_allocation_history_respects_department_scoping(self):
        cs = Department.objects.create(code='CS', name='Computer Science')
        math = Department.objects.create(code='MATH', name='Mathematics')
        hod_role = ensure_role('HOD')
        hod_cs = get_user_model().objects.create_user(
            username='hod.cs',
            email='hod.cs@gujaratvidyapith.org',
            password='pw123456',
            role=hod_role,
            department=cs,
        )

        AllocationRun.objects.create(department=cs, mode=AllocationRun.Mode.UNASSIGNED_ONLY, assigned_count=5)
        AllocationRun.objects.create(department=math, mode=AllocationRun.Mode.UNASSIGNED_ONLY, assigned_count=4)

        # HOD of CS clearing history only removes CS runs, leaving Math untouched
        self.client.force_login(hod_cs)
        self.client.post(reverse('projects:clear_allocation_history'))
        self.assertEqual(AllocationRun.objects.filter(department=cs).count(), 0)
        self.assertEqual(AllocationRun.objects.filter(department=math).count(), 1)

        # Admin clearing all history removes remaining runs
        self.client.force_login(self.admin_user)
        self.client.post(reverse('projects:clear_allocation_history'))
        self.assertEqual(AllocationRun.objects.count(), 0)

    def test_remove_all_allocations_respects_department_scoping(self):
        cs = Department.objects.create(code='CS', name='Computer Science')
        math = Department.objects.create(code='MATH', name='Mathematics')
        hod_role = ensure_role('HOD')
        hod_cs = get_user_model().objects.create_user(
            username='hod.cs',
            email='hod.cs@gujaratvidyapith.org',
            password='pw123456',
            role=hod_role,
            department=cs,
        )

        f_cs = Faculty.objects.create(employee_id='CS-F1', name='CS Prof', department=cs, is_active=True)
        f_math = Faculty.objects.create(employee_id='M-F1', name='Math Prof', department=math, is_active=True)

        s_cs_locked = Student.objects.create(
            enrollment_no='CS01',
            name='CS Locked',
            department=cs,
            assigned_faculty=f_cs,
            allocation_status=Student.AllocationStatus.MANUAL,
            is_locked=True,
        )
        s_math = Student.objects.create(
            enrollment_no='M01',
            name='Math Assigned',
            department=math,
            assigned_faculty=f_math,
            allocation_status=Student.AllocationStatus.MATCHED,
            is_locked=False,
        )

        # HOD of CS removes all CS allocations (including locked) without touching Math
        self.client.force_login(hod_cs)
        self.client.post(reverse('projects:clear_all_allocations'))
        s_cs_locked.refresh_from_db()
        s_math.refresh_from_db()
        self.assertIsNone(s_cs_locked.assigned_faculty)
        self.assertEqual(s_cs_locked.allocation_status, Student.AllocationStatus.UNASSIGNED)
        self.assertFalse(s_cs_locked.is_locked)
        self.assertEqual(s_math.assigned_faculty, f_math)

    def test_user_admin_form_hashes_password(self):
        form = UserAdminForm(data={
            'username': 'admin_created',
            'full_name': 'Admin Created',
            'email': 'ac@gujaratvidyapith.org',
            'role': self.faculty_role.id,
            'is_active': True,
            'new_password': 'plainpassword123',
        })
        self.assertTrue(form.is_valid(), form.errors)
        created = form.save()
        self.assertTrue(created.password.startswith('$2'))
        self.assertIsNotNone(authenticate_user_credentials('ac@gujaratvidyapith.org', 'plainpassword123'))

    def test_password_reset_flow(self):
        _, token = create_password_reset(self.faculty_user)
        ok, _ = consume_password_reset(token, 'newpass999')
        self.assertTrue(ok)
        self.assertIsNotNone(authenticate_user_credentials('gv-f01', 'newpass999'))

    def test_admin_portal_views_and_view_switcher(self):
        self.client.force_login(self.admin_user)
        self.assertEqual(self.client.get(reverse('projects:dashboard')).status_code, 200)

        student = Student.objects.create(enrollment_no='S01', name='Amit')
        student.technologies.add(self.ai)

        alloc_resp = self.client.post(
            reverse('projects:allocation_panel'),
            {'mode': 'unassigned_only'},
            follow=True,
        )
        self.assertEqual(alloc_resp.status_code, 200)
        student.refresh_from_db()
        self.assertEqual(student.assigned_faculty, self.faculty)

        # Admin can switch view mode to Faculty and back
        self.client.post(reverse('accounts:switch_view'), {'active_view': 'Faculty'})
        faculty_dash = self.client.get(reverse('projects:dashboard'))
        self.assertContains(faculty_dash, 'Faculty Project Guidance Workspace')

        self.client.post(reverse('accounts:switch_view'), {'active_view': 'Administrator'})
        upload = SimpleUploadedFile(
            'students.csv',
            b'enrollment_no,name,technologies\nS99,New Student,AI\n',
            content_type='text/csv',
        )
        resp = self.client.post(
            reverse('projects:student_import'),
            {'csv_file': upload},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(Student.objects.filter(enrollment_no='S99').exists())

        csv_resp = self.client.get(reverse('projects:export_allocations_csv'))
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn('S01', csv_resp.content.decode('utf-8'))
        xlsx_resp = self.client.get(reverse('projects:export_allocations_xlsx'))
        self.assertEqual(xlsx_resp.status_code, 200)
        self.assertIn('spreadsheetml', xlsx_resp['Content-Type'])
        self.assertEqual(self.client.get(reverse('projects:student_sample_xlsx')).status_code, 200)
        self.assertEqual(self.client.get(reverse('projects:faculty_sample_xlsx')).status_code, 200)
        report_resp = self.client.get(reverse('projects:allocation_report'))
        self.assertContains(report_resp, 'Gujarat Vidyapith')

        # Faculty login sees their assigned student
        self.client.force_login(self.faculty_user)
        fac_resp = self.client.get(reverse('projects:dashboard'))
        self.assertContains(fac_resp, 'Amit')
