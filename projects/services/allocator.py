from dataclasses import dataclass
import random

from django.db import transaction

from projects.models import AllocationRun, Department, Faculty, Student


@dataclass
class AllocationResult:
    """Summary of a completed allocation run."""

    run: AllocationRun | None
    total_students: int
    active_faculties: int
    assigned_count: int
    matched_count: int
    fallback_count: int
    message: str


def _compute_target_loads(
    faculties: list[Faculty],
    locked_counts: dict[int, int],
    num_to_assign: int,
    rng: random.Random,
) -> dict[int, int]:
    """
    Compute fair target student counts per faculty using water-filling.

    Ensures every active faculty ends up with floor(N/F) or ceil(N/F) students
    when starting fresh, and balances remaining slots fairly when locked
    assignments already exist.
    """
    target_loads = dict(locked_counts)
    faculty_ids = [f.id for f in faculties]
    rng.shuffle(faculty_ids)

    for _ in range(num_to_assign):
        min_load = min(target_loads.values())
        candidates = [fid for fid in faculty_ids if target_loads[fid] == min_load]
        chosen_id = rng.choice(candidates)
        target_loads[chosen_id] += 1

    return target_loads


@transaction.atomic
def run_balanced_allocation(
    *,
    mode: str = AllocationRun.Mode.UNASSIGNED_ONLY,
    department: Department | None = None,
    user=None,
    seed: int | None = None,
) -> AllocationResult:
    """
    Assign students to active faculties using a strict equal-balance,
    specialization-first, random-fallback algorithm (optionally scoped to a department).
    """
    rng = random.Random(seed)
    if department is None and Department.objects.filter(is_active=True).exists():
        raise ValueError('Please select a specific department for allocation. Departments are kept strictly separate.')

    faculty_qs = Faculty.objects.filter(is_active=True).prefetch_related('specializations')
    student_qs = Student.objects.select_related('assigned_faculty').prefetch_related('technologies')

    if department is not None:
        faculty_qs = faculty_qs.filter(department=department)
        student_qs = student_qs.filter(department=department)

    faculties = list(faculty_qs)
    if not faculties:
        scope = f' for {department.code}' if department else ''
        raise ValueError(f'No active faculties are available for allocation{scope}.')

    if mode == AllocationRun.Mode.RESET_UNLOCKED:
        student_qs.filter(is_locked=False).update(
            assigned_faculty=None,
            allocation_status=Student.AllocationStatus.UNASSIGNED,
        )

    all_students = list(student_qs)
    active_faculty_ids = {f.id for f in faculties}

    locked_counts: dict[int, int] = {f.id: 0 for f in faculties}
    to_assign: list[Student] = []

    for student in all_students:
        if student.assigned_faculty_id is None:
            to_assign.append(student)
        elif student.assigned_faculty_id in active_faculty_ids:
            locked_counts[student.assigned_faculty_id] += 1

    if not to_assign:
        return AllocationResult(
            run=None,
            total_students=len(all_students),
            active_faculties=len(faculties),
            assigned_count=0,
            matched_count=0,
            fallback_count=0,
            message='No unassigned students found to allocate.',
        )

    target_loads = _compute_target_loads(faculties, locked_counts, len(to_assign), rng)
    current_loads = dict(locked_counts)
    remaining_slots = {fid: target_loads[fid] - locked_counts[fid] for fid in target_loads}

    faculty_techs = {
        f.id: {t.id for t in f.specializations.all()}
        for f in faculties
    }
    faculty_by_id = {f.id: f for f in faculties}
    student_techs = {
        s.id: {t.id for t in s.technologies.all()}
        for s in to_assign
    }

    # Phase 1: Specialization-matched assignment within fair per-faculty caps.
    with_tech = [s for s in to_assign if student_techs[s.id]]
    without_tech = [s for s in to_assign if not student_techs[s.id]]

    rng.shuffle(with_tech)
    # Most Constrained Variable ordering: students with fewer matching faculties go first.
    with_tech.sort(
        key=lambda s: sum(
            1
            for fid, f_tech_ids in faculty_techs.items()
            if remaining_slots[fid] > 0 and (student_techs[s.id] & f_tech_ids)
        )
    )

    matched_count = 0
    unmatched_overflow: list[Student] = []

    for student in with_tech:
        s_tech_ids = student_techs[student.id]
        eligible = [
            fid
            for fid, f_tech_ids in faculty_techs.items()
            if remaining_slots[fid] > 0 and (s_tech_ids & f_tech_ids)
        ]
        if not eligible:
            unmatched_overflow.append(student)
            continue

        min_load = min(current_loads[fid] for fid in eligible)
        min_load_candidates = [fid for fid in eligible if current_loads[fid] == min_load]
        # Among equally loaded matching faculties, prefer higher tech overlap, breaking ties randomly.
        max_overlap = max(len(s_tech_ids & faculty_techs[fid]) for fid in min_load_candidates)
        best_candidates = [
            fid
            for fid in min_load_candidates
            if len(s_tech_ids & faculty_techs[fid]) == max_overlap
        ]
        chosen_fid = rng.choice(best_candidates)

        student.assigned_faculty = faculty_by_id[chosen_fid]
        student.allocation_status = Student.AllocationStatus.MATCHED
        remaining_slots[chosen_fid] -= 1
        current_loads[chosen_fid] += 1
        matched_count += 1

    # Phase 2: Random balanced fallback for undefined-subject or overflow students.
    fallback_pool = without_tech + unmatched_overflow
    rng.shuffle(fallback_pool)
    fallback_count = 0

    for student in fallback_pool:
        available = [fid for fid, slots in remaining_slots.items() if slots > 0]
        min_load = min(current_loads[fid] for fid in available)
        min_load_candidates = [fid for fid in available if current_loads[fid] == min_load]
        chosen_fid = rng.choice(min_load_candidates)

        student.assigned_faculty = faculty_by_id[chosen_fid]
        student.allocation_status = Student.AllocationStatus.RANDOM_FALLBACK
        remaining_slots[chosen_fid] -= 1
        current_loads[chosen_fid] += 1
        fallback_count += 1

    Student.objects.bulk_update(to_assign, ['assigned_faculty', 'allocation_status'])

    scope_label = f' ({department.code})' if department else ''
    run = AllocationRun.objects.create(
        run_by=user if (user and user.is_authenticated) else None,
        department=department,
        mode=mode,
        total_students=len(all_students),
        active_faculties=len(faculties),
        assigned_count=len(to_assign),
        matched_count=matched_count,
        fallback_count=fallback_count,
        notes=(
            f'Allocated {len(to_assign)} students across {len(faculties)} active faculties{scope_label} '
            f'({matched_count} specialization matched, {fallback_count} random fallback).'
        ),
    )

    return AllocationResult(
        run=run,
        total_students=len(all_students),
        active_faculties=len(faculties),
        assigned_count=len(to_assign),
        matched_count=matched_count,
        fallback_count=fallback_count,
        message=run.notes,
    )
