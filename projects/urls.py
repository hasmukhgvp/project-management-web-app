from django.urls import path

from . import views

app_name = 'projects'

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('my-project/', views.student_self_project, name='student_self_project'),

    path('technologies/', views.technology_list, name='technology_list'),
    path('technologies/<int:pk>/edit/', views.technology_edit, name='technology_edit'),
    path('technologies/<int:pk>/delete/', views.technology_delete, name='technology_delete'),

    path('departments/', views.department_list, name='department_list'),
    path('departments/<int:pk>/edit/', views.department_edit, name='department_edit'),
    path('departments/<int:pk>/toggle-active/', views.department_toggle_active, name='department_toggle_active'),
    path('departments/<int:pk>/delete/', views.department_delete, name='department_delete'),

    path('programmes/', views.program_list, name='program_list'),
    path('programmes/<int:pk>/edit/', views.program_edit, name='program_edit'),
    path('programmes/<int:pk>/toggle-active/', views.program_toggle_active, name='program_toggle_active'),
    path('programmes/<int:pk>/delete/', views.program_delete, name='program_delete'),
    path('semesters/<int:pk>/toggle-active/', views.semester_toggle_active, name='semester_toggle_active'),
    path('semesters/<int:pk>/delete/', views.semester_delete, name='semester_delete'),

    path('faculties/', views.faculty_list, name='faculty_list'),
    path('faculties/new/', views.faculty_create, name='faculty_create'),
    path('faculties/<int:pk>/edit/', views.faculty_edit, name='faculty_edit'),
    path('faculties/<int:pk>/toggle-active/', views.faculty_toggle_active, name='faculty_toggle_active'),
    path('faculties/<int:pk>/set-max/', views.faculty_set_max_students, name='faculty_set_max_students'),
    path('faculties/<int:pk>/delete/', views.faculty_delete, name='faculty_delete'),
    path('faculties/import/', views.faculty_import, name='faculty_import'),
    path('faculties/export-csv/', views.export_faculties_csv, name='export_faculties_csv'),
    path('faculties/export-xlsx/', views.export_faculties_xlsx, name='export_faculties_xlsx'),
    path('faculties/sample-csv/', views.faculty_sample_csv, name='faculty_sample_csv'),
    path('faculties/sample-xlsx/', views.faculty_sample_xlsx, name='faculty_sample_xlsx'),

    path('students/', views.student_list, name='student_list'),
    path('students/new/', views.student_create, name='student_create'),
    path('students/<int:pk>/edit/', views.student_edit, name='student_edit'),
    path('students/<int:pk>/delete/', views.student_delete, name='student_delete'),
    path('students/<int:pk>/toggle-lock/', views.student_toggle_lock, name='student_toggle_lock'),
    path('students/<int:pk>/assign/', views.student_quick_assign, name='student_quick_assign'),
    path('students/import/', views.student_import, name='student_import'),
    path('students/export-csv/', views.export_students_csv, name='export_students_csv'),
    path('students/export-xlsx/', views.export_students_xlsx, name='export_students_xlsx'),
    path('students/sample-csv/', views.student_sample_csv, name='student_sample_csv'),
    path('students/sample-xlsx/', views.student_sample_xlsx, name='student_sample_xlsx'),

    path('allocate/', views.allocation_panel, name='allocation_panel'),
    path('allocate/clear-allocations/', views.clear_all_allocations, name='clear_all_allocations'),
    path('allocate/clear-history/', views.clear_allocation_history, name='clear_allocation_history'),
    path('allocate/send-emails/', views.send_allocation_emails_view, name='send_allocation_emails'),
    path('allocate/export-csv/', views.export_allocations_csv, name='export_allocations_csv'),
    path('allocate/export-xlsx/', views.export_allocations_xlsx, name='export_allocations_xlsx'),
    path('allocate/report/', views.allocation_report, name='allocation_report'),
]
