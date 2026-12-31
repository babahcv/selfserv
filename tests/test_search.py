"""Unit tests for tokenized search filtering helpers."""

from __future__ import annotations

import unittest

from selfservice.config import ActionButtonSpec, ActionSpec, CategorySpec, PackageItemSpec
from selfservice.runner import ExecutionResult
from selfservice.search import (
    filter_actions,
    filter_history,
    filter_packages,
    matches_query,
    tokenize_query,
)


class SearchTests(unittest.TestCase):
    def test_tokenize_query_handles_whitespace_and_case(self) -> None:
        self.assertEqual(tokenize_query("  Місце   ДИСК "), ["місце", "диск"])
        self.assertEqual(tokenize_query(""), [])
        self.assertEqual(tokenize_query("   "), [])

    def test_matches_query_multi_word_any_order(self) -> None:
        self.assertTrue(matches_query("місце диск", "Вільне місце на диску (/)"))
        self.assertTrue(matches_query("vlc player", "VLC Media Player"))
        self.assertFalse(matches_query("vlc gimp", "VLC Media Player"))
        self.assertTrue(matches_query("", "anything"))

    def test_filter_actions_matches_fields_category_and_buttons(self) -> None:
        categories = [
            CategorySpec(id="network", title="Мережа"),
            CategorySpec(id="system", title="Система"),
        ]
        actions = [
            ActionSpec(
                id="ping-host",
                title="Перевірка з'єднання",
                description="Ping до вибраного вузла",
                category="network",
                buttons=[ActionButtonSpec(id="run", title="Запустити пінг", command="ping")],
            ),
            ActionSpec(
                id="disk-usage",
                title="Використання диска",
                description="Показує вільне місце на диску",
                category="system",
            ),
        ]

        self.assertEqual([a.id for a in filter_actions(actions, "місце диск", categories)], ["disk-usage"])
        self.assertEqual([a.id for a in filter_actions(actions, "мережа", categories)], ["ping-host"])
        self.assertEqual([a.id for a in filter_actions(actions, "пінг запустити", categories)], ["ping-host"])
        self.assertEqual([a.id for a in filter_actions(actions, "ping-host", categories)], ["ping-host"])
        self.assertEqual(filter_actions(actions, "неіснуюче", categories), [])
        self.assertEqual(len(filter_actions(actions, "", categories)), 2)

    def test_filter_packages(self) -> None:
        packages = [
            PackageItemSpec(
                id="vlc",
                title="VLC Media Player",
                description="Універсальний медіаплеєр для відео та аудіо",
                category="media",
            ),
            PackageItemSpec(
                id="git",
                title="Git",
                description="Система контролю версій",
                category="tools",
            ),
        ]

        self.assertEqual([p.id for p in filter_packages(packages, "vlc player")], ["vlc"])
        self.assertEqual([p.id for p in filter_packages(packages, "аудіо media")], ["vlc"])
        self.assertEqual([p.id for p in filter_packages(packages, "tools git")], ["git"])
        self.assertEqual(filter_packages(packages, "docker"), [])

    def test_filter_history_matches_title_id_command_and_output(self) -> None:
        records = [
            ExecutionResult(
                action_id="disk-usage",
                action_title="Використання диска",
                command_display="df -h",
                exit_code=0,
                output="/dev/sda1 100G 40G 60G",
                duration_sec=0.2,
                timestamp="2026-12-28T10:00:00+02:00",
            ),
            ExecutionResult(
                action_id="ping-host",
                action_title="Ping вузла",
                command_display="ping -c 4 8.8.8.8",
                exit_code=0,
                output="4 packets transmitted, 4 received",
                duration_sec=3.1,
                timestamp="2026-12-28T11:00:00+02:00",
            ),
        ]

        self.assertEqual([r.action_id for r in filter_history(records, "диск df")], ["disk-usage"])
        self.assertEqual([r.action_id for r in filter_history(records, "sda1")], ["disk-usage"])
        self.assertEqual([r.action_id for r in filter_history(records, "8.8.8.8 received")], ["ping-host"])
        self.assertEqual(filter_history(records, "missing"), [])


if __name__ == "__main__":
    unittest.main()
