from dataclasses import dataclass, field
from difflib import SequenceMatcher
import re

from projects.models import Student, Technology


def normalize_tech_text(value: str) -> str:
    """Normalize technology names for case-, punctuation-, and whitespace-insensitive matching."""
    cleaned = (value or '').strip().lower()
    cleaned = cleaned.replace('.', '')
    cleaned = re.sub(r'[-_/]+', ' ', cleaned)
    cleaned = re.sub(r'[^a-z0-9\s+#]', ' ', cleaned)
    return re.sub(r'\s+', ' ', cleaned).strip()


def split_tech_tokens(raw_value: str) -> list[str]:
    """Split a delimited technology string into trimmed non-empty tokens."""
    if not raw_value or not raw_value.strip():
        return []
    return [part.strip() for part in re.split(r'[;|,]', raw_value) if part.strip()]


@dataclass
class TechResolutionResult:
    matched: list[Technology] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)


def _build_lookup_tables():
    """Build exact normalized lookup dicts and fuzzy candidate pairs from all Technology rows."""
    exact_names: dict[str, Technology] = {}
    exact_aliases: dict[str, Technology] = {}
    fuzzy_candidates: list[tuple[str, Technology]] = []

    for tech in Technology.objects.all():
        norm_name = normalize_tech_text(tech.name)
        if norm_name:
            exact_names[norm_name] = tech
            fuzzy_candidates.append((norm_name, tech))
        for alias in tech.alias_list():
            norm_alias = normalize_tech_text(alias)
            if norm_alias:
                exact_aliases.setdefault(norm_alias, tech)
                fuzzy_candidates.append((norm_alias, tech))

    return exact_names, exact_aliases, fuzzy_candidates


def resolve_technologies(
    raw_value: str,
    *,
    create_missing: bool = False,
    fuzzy_threshold: float = 0.80,
) -> TechResolutionResult:
    """
    Resolve raw CSV/text technology tokens against existing Technologies using:
    1. Exact normalized name match (handles case, punctuation, extra whitespace)
    2. Exact normalized alias match (handles synonyms, abbreviations, sub-topics)
    3. Fuzzy similarity match (handles minor spelling mistakes for tokens >= 4 chars)
    4. Optional creation when create_missing=True; otherwise records as unmatched.
    """
    tokens = split_tech_tokens(raw_value)
    result = TechResolutionResult()
    if not tokens:
        return result

    exact_names, exact_aliases, fuzzy_candidates = _build_lookup_tables()
    seen_ids: set[int] = set()

    def _add(tech: Technology):
        if tech.id not in seen_ids:
            seen_ids.add(tech.id)
            result.matched.append(tech)

    for token in tokens:
        norm = normalize_tech_text(token)
        if not norm:
            continue

        if norm in exact_names:
            _add(exact_names[norm])
            continue

        if norm in exact_aliases:
            tech = exact_aliases[norm]
            _add(tech)
            continue

        # Fuzzy match for spelling mistakes (avoid false positives on very short acronyms <= 3 chars)
        best_tech = None
        best_ratio = 0.0
        if len(norm) >= 4:
            for candidate_norm, candidate_tech in fuzzy_candidates:
                if len(candidate_norm) < 4:
                    continue
                ratio = SequenceMatcher(None, norm, candidate_norm).ratio()
                if ratio >= fuzzy_threshold and ratio > best_ratio:
                    best_ratio = ratio
                    best_tech = candidate_tech

        if best_tech is not None:
            _add(best_tech)
            result.notes.append(f'Matched "{token}" → "{best_tech.name}" (spelling/fuzzy match)')
            continue

        if create_missing:
            new_tech = Technology.objects.create(name=token)
            exact_names[norm] = new_tech
            fuzzy_candidates.append((norm, new_tech))
            _add(new_tech)
        else:
            result.unmatched.append(token)

    return result


def resync_student_raw_technologies() -> tuple[int, int]:
    """
    Re-evaluate stored raw_technologies on students against current Technologies & aliases.
    Useful after adding new aliases or technologies.
    """
    updated_students = 0
    linked_tags = 0

    for student in Student.objects.exclude(raw_technologies='').prefetch_related('technologies'):
        res = resolve_technologies(student.raw_technologies, create_missing=False)
        existing_ids = set(student.technologies.values_list('id', flat=True))
        new_techs = [t for t in res.matched if t.id not in existing_ids]
        if new_techs:
            student.technologies.add(*new_techs)
            updated_students += 1
            linked_tags += len(new_techs)

    return updated_students, linked_tags
