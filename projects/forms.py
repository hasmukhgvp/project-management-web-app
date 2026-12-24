from django import forms

from .models import Department, Faculty, Program, Semester, Student, Technology


class DepartmentForm(forms.ModelForm):
    """Form for creating or updating an academic department."""

    class Meta:
        model = Department
        fields = ['code', 'name', 'is_active']
        widgets = {
            'code': forms.TextInput(attrs={'placeholder': 'e.g., CS'}),
            'name': forms.TextInput(attrs={'placeholder': 'e.g., Department of Computer Science'}),
        }


class ProgramForm(forms.ModelForm):
    """Form for creating or updating an academic programme."""

    auto_create_semesters = forms.BooleanField(
        required=False,
        initial=True,
        label='Auto-create semesters 1 through total semesters',
    )

    class Meta:
        model = Program
        fields = ['department', 'code', 'name', 'total_semesters', 'is_active']
        widgets = {
            'code': forms.TextInput(attrs={'placeholder': 'e.g., MCA'}),
            'name': forms.TextInput(attrs={'placeholder': 'e.g., Master of Computer Applications'}),
            'total_semesters': forms.NumberInput(attrs={'min': 1, 'max': 12}),
        }

    def __init__(self, *args, scoped_department=None, **kwargs):
        super().__init__(*args, **kwargs)
        if scoped_department is not None:
            self.fields['department'].queryset = Department.objects.filter(pk=scoped_department.pk)
            self.fields['department'].initial = scoped_department
            self.fields['department'].required = True
            self.fields['department'].empty_label = None
        else:
            self.fields['department'].queryset = Department.objects.filter(is_active=True)
            self.fields['department'].required = False
            self.fields['department'].empty_label = '-- Optional / Shared --'


class SemesterForm(forms.ModelForm):
    """Form for adding a specific semester to a programme."""

    class Meta:
        model = Semester
        fields = ['program', 'number', 'label', 'is_active']
        widgets = {
            'number': forms.NumberInput(attrs={'min': 1, 'max': 12, 'placeholder': 'e.g., 4'}),
            'label': forms.TextInput(attrs={'placeholder': 'Optional label, e.g., Semester 4 (Project)'}),
        }

    def __init__(self, *args, scoped_department=None, **kwargs):
        super().__init__(*args, **kwargs)
        if scoped_department is not None:
            self.fields['program'].queryset = Program.objects.filter(department=scoped_department)


class TechnologyForm(forms.ModelForm):
    """Form for creating or updating a project technology/subject."""

    class Meta:
        model = Technology
        fields = ['name', 'aliases', 'description']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g., AI'}),
            'aliases': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 2,
                'placeholder': 'Comma-separated synonyms/abbreviations, e.g., Artificial Intelligence, ML, Deep Learning',
            }),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 2}),
        }


class FacultyForm(forms.ModelForm):
    """Form for creating or updating a faculty guide and specializations."""

    class Meta:
        model = Faculty
        fields = ['department', 'employee_id', 'name', 'email', 'designation', 'max_students', 'specializations', 'is_active']
        widgets = {
            'employee_id': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g., GV-01'}),
            'name': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Dr. ...'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'designation': forms.TextInput(attrs={'class': 'form-control'}),
            'max_students': forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'placeholder': 'Leave blank for auto-balance'}),
            'specializations': forms.CheckboxSelectMultiple(),
            'is_active': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, scoped_department=None, **kwargs):
        super().__init__(*args, **kwargs)
        if scoped_department is not None:
            self.fields['department'].queryset = Department.objects.filter(pk=scoped_department.pk)
            self.fields['department'].initial = scoped_department
            self.fields['department'].required = True
            self.fields['department'].empty_label = None
        else:
            self.fields['department'].queryset = Department.objects.filter(is_active=True)
            self.fields['department'].required = False
            self.fields['department'].empty_label = '-- Select Department --'


class StudentForm(forms.ModelForm):
    """Form for creating or updating a student and their project details."""

    class Meta:
        model = Student
        fields = [
            'department',
            'enrollment_no',
            'name',
            'email',
            'program',
            'semester',
            'project_title',
            'project_description',
            'technologies',
            'assigned_faculty',
            'is_locked',
        ]
        widgets = {
            'enrollment_no': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g., 2026MCA001'}),
            'name': forms.TextInput(attrs={'class': 'form-control'}),
            'email': forms.EmailInput(attrs={'class': 'form-control'}),
            'program': forms.TextInput(attrs={'class': 'form-control'}),
            'semester': forms.NumberInput(attrs={'class': 'form-control', 'min': 1, 'max': 12}),
            'project_title': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Leave blank if undecided'}),
            'project_description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'technologies': forms.CheckboxSelectMultiple(),
            'assigned_faculty': forms.Select(attrs={'class': 'form-select'}),
            'is_locked': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        }

    def __init__(self, *args, scoped_department=None, **kwargs):
        super().__init__(*args, **kwargs)
        if scoped_department is not None:
            self.fields['department'].queryset = Department.objects.filter(pk=scoped_department.pk)
            self.fields['department'].initial = scoped_department
            self.fields['department'].required = True
            self.fields['department'].empty_label = None
            self.fields['assigned_faculty'].queryset = Faculty.objects.filter(
                is_active=True, department=scoped_department
            )
        else:
            self.fields['department'].queryset = Department.objects.filter(is_active=True)
            self.fields['department'].required = False
            self.fields['department'].empty_label = '-- Select Department --'
            self.fields['assigned_faculty'].queryset = Faculty.objects.filter(is_active=True)
        self.fields['assigned_faculty'].required = False

    def clean(self):
        cleaned = super().clean()
        dept = cleaned.get('department')
        faculty = cleaned.get('assigned_faculty')
        if dept and faculty and faculty.department_id and faculty.department_id != dept.id:
            self.add_error(
                'assigned_faculty',
                f'Selected faculty belongs to {faculty.department.code}, not {dept.code}. Departments must remain separate.',
            )
        return cleaned


class CSVImportForm(forms.Form):
    """Form for uploading a CSV or Excel (.xlsx) file for bulk import."""

    csv_file = forms.FileField(
        label='CSV or Excel (.xlsx) File',
        help_text='Upload a .xlsx Excel workbook or UTF-8 .csv file matching the sample header format.',
        widget=forms.ClearableFileInput(
            attrs={
                'class': 'form-control',
                'accept': '.csv,.xlsx,.xlsm,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            }
        ),
    )
    default_department = forms.ModelChoiceField(
        queryset=Department.objects.filter(is_active=True),
        required=False,
        empty_label='-- Use column in file / Unassigned --',
        label='Default Department (used if file has no "department" column)',
    )
    create_missing_techs = forms.BooleanField(
        required=False,
        initial=False,
        label='Create new technologies if not found in the system (otherwise leave unmatched for random fallback or alias mapping)',
    )

    def __init__(self, *args, scoped_department=None, **kwargs):
        super().__init__(*args, **kwargs)
        if scoped_department is not None:
            self.fields['default_department'].queryset = Department.objects.filter(pk=scoped_department.pk)
            self.fields['default_department'].initial = scoped_department
            self.fields['default_department'].required = True
            self.fields['default_department'].empty_label = None
        else:
            self.fields['default_department'].queryset = Department.objects.filter(is_active=True)

    def clean_csv_file(self):
        uploaded = self.cleaned_data['csv_file']
        lower = uploaded.name.lower()
        if not lower.endswith(('.csv', '.xlsx', '.xlsm')):
            raise forms.ValidationError('Please upload a valid .xlsx or .csv file.')
        return uploaded


class StudentProjectSelfForm(forms.ModelForm):
    """Form allowing a student to update their own project topic & technologies."""

    class Meta:
        model = Student
        fields = ['project_title', 'project_description', 'technologies']
        widgets = {
            'project_title': forms.TextInput(attrs={'placeholder': 'Enter your project title (optional)'}),
            'project_description': forms.Textarea(attrs={'rows': 3, 'placeholder': 'Brief description of your project'}),
            'technologies': forms.CheckboxSelectMultiple(),
        }
