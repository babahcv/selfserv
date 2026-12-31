"""Pure filtering helpers for SelfService search."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from selfservice.config import ActionSpec, CategorySpec, PackageItemSpec
    from selfservice.runner import ExecutionResult


def tokenize_query(query: str) -> list[str]:
    """Split a search query into lowercase whitespace-separated tokens."""
    return [tok for tok in query.strip().lower().split() if tok]


def matches_query(query: str | list[str], *fields: str) -> bool:
    """Return True if every token in query appears in at least one field."""
    tokens = query if isinstance(query, list) else tokenize_query(query)
    if not tokens:
        return True
    haystack = " ".join(f for f in fields if f).lower()
    return all(token in haystack for token in tokens)


def filter_actions(
    actions: list[ActionSpec],
    query: str,
    categories: list[CategorySpec] | None = None,
) -> list[ActionSpec]:
    """Filter actions by title, description, id, category title, and button titles."""
    tokens = tokenize_query(query)
    if not tokens:
        return list(actions)

    cat_titles = {cat.id: cat.title for cat in (categories or [])}
    result: list[ActionSpec] = []
    for action in actions:
        button_titles = " ".join(btn.title for btn in action.buttons)
        if matches_query(
            tokens,
            action.title,
            action.description,
            action.id,
            cat_titles.get(action.category, ""),
            button_titles,
        ):
            result.append(action)
    return result


def filter_packages(packages: list[PackageItemSpec], query: str) -> list[PackageItemSpec]:
    """Filter packages by title, description, id, and category."""
    tokens = tokenize_query(query)
    if not tokens:
        return list(packages)
    return [
        pkg
        for pkg in packages
        if matches_query(tokens, pkg.title, pkg.description, pkg.id, pkg.category)
    ]


def filter_history(records: list[ExecutionResult], query: str) -> list[ExecutionResult]:
    """Filter history records by action title, action id, command, and output."""
    tokens = tokenize_query(query)
    if not tokens:
        return list(records)
    return [
        rec
        for rec in records
        if matches_query(tokens, rec.action_title, rec.action_id, rec.command_display, rec.output)
    ]
