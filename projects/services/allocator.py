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
    unassigned_count: int
    message: str


def _compute_target_loads(
    faculties: list[Faculty],
    locked_counts: dict[int, int],
    num_to_assign: int,
    rng: random.Random,
) -> dict[int, int]:
    """
    Compute target student counts per faculty honoring per-faculty max_students ceilings.

    1. Faculties with max_students set are allocated up to their ceiling first.
    2. Remaining unassigned students are evenly water-filled across uncapped faculties.
    3. If all faculties are capped and total remaining capacity < num_to_assign,
       overflow students are left unassigned rather than exceeding any ceiling.
    """
    target_loads = dict(locked_counts)
    capped = [f for f in faculties if f.max_students is not None]
    uncapped = [f for f in faculties if f.max_students is None]

    capped_slots = {
        f.id: max(0, f.max_students - locked_counts[f.id])
        for f in capped
    }
    total_capped_slots = sum(capped_slots.values())

    if total_capped_slots <= num_to_assign:
        for f in capped:
            target_loads[f.id] += capped_slots[f.id]
        rem_to_assign = num_to_assign - total_capped_slots
    else:
        capped_ids = [f.id for f in capped]
        rng.shuffle(capped_ids)
        remaining_cap = dict(capped_slots)
        for _ in range(num_to_assign):
            eligible_ids = [fid for fid in capped_ids if remaining_cap[fid] > 0]
            if not eligible_ids:
                break
            min_load = min(target_loads[fid] for fid in eligible_ids)
            candidates = [fid for fid in eligible_ids if target_loads[fid] == min_load]
            chosen_id = rng.choice(candidates)
            target_loads[chosen_id] += 1
            remaining_cap[chosen_id] -= 1
        rem_to_assign = 0

    if rem_to_assign > 0 and uncapped:
        uncapped_ids = [f.id for f in uncapped]
        rng.shuffle(uncapped_ids)
        for _ in range(rem_to_assign):
            min_load = min(target_loads[fid] for fid in uncapped_ids)
            candidates = [fid for fid in uncapped_ids if target_loads[fid] == min_load]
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
    Assign students to active faculties using per-faculty max_students ceilings,
    even balancing across remaining faculties, specialization matching, and random fallback.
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
            unassigned_count=0,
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

    # Phase 1: Specialization-matched assignment within target slots.
    with_tech = [s for s in to_assign if student_techs[s.id]]
    without_tech = [s for s in to_assign if not student_techs[s.id]]

    rng.shuffle(with_tech)
    with_tech.sort(
        key=lambda s: sum(
            1
            for fid, f_tech_ids in faculty_techs.items()
            if remaining_slots[fid] > 0 and (student_techs[s.id] & f_tech_ids)
        )
    )

    matched_count = 0
    unmatched_overflow: list[Student] = []
    assigned_students: list[Student] = []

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
        assigned_students.append(student)

    # Phase 2: Random fallback for undefined-subject or overflow students.
    fallback_pool = without_tech + unmatched_overflow
    rng.shuffle(fallback_pool)
    fallback_count = 0

    for student in fallback_pool:
        available = [fid for fid, slots in remaining_slots.items() if slots > 0]
        if not available:
            break
        min_load = min(current_loads[fid] for fid in available)
        min_load_candidates = [fid for fid in available if current_loads[fid] == min_load]
        chosen_fid = rng.choice(min_load_candidates)

        student.assigned_faculty = faculty_by_id[chosen_fid]
        student.allocation_status = Student.AllocationStatus.RANDOM_FALLBACK
        remaining_slots[chosen_fid] -= 1
        current_loads[chosen_fid] += 1
        fallback_count += 1
        assigned_students.append(student)

    if assigned_students:
        Student.objects.bulk_update(assigned_students, ['assigned_faculty', 'allocation_status'])

    actual_assigned = matched_count + fallback_count
    leftover_unassigned = len(to_assign) - actual_assigned

    scope_label = f' ({department.code})' if department else ''
    notes = (
        f'Allocated {actual_assigned} students across {len(faculties)} active faculties{scope_label} '
        f'({matched_count} specialization matched, {fallback_count} random fallback).'
    )
    if leftover_unassigned > 0:
        notes += (
            f' Warning: {leftover_unassigned} student(s) remained unassigned because '
            'all active faculties reached their max_students ceiling.'
        )

    run = AllocationRun.objects.create(
        run_by=user if (user and user.is_authenticated) else None,
        department=department,
        mode=mode,
        total_students=len(all_students),
        active_faculties=len(faculties),
        assigned_count=actual_assigned,
        matched_count=matched_count,
        fallback_count=fallback_count,
        notes=notes,
    )

    return AllocationResult(
        run=run,
        total_students=len(all_students),
        active_faculties=len(faculties),
        assigned_count=actual_assigned,
        matched_count=matched_count,
        fallback_count=fallback_count,
        unassigned_count=leftover_unassigned,
        message=notes,
    )
