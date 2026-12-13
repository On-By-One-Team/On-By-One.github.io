import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SPEC = importlib.util.spec_from_file_location(
    "fetch_dashboard_data", Path(__file__).with_name("fetch-dashboard-data.py")
)
fetch_dashboard_data = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = fetch_dashboard_data
SPEC.loader.exec_module(fetch_dashboard_data)


def make_field_values(
    *,
    status: str | None = "Done",
    sprint: str | None = "Sprint 2",
    sprint_start: str | None = "2026-11-23",
    sprint_duration: int | None = 14,
    role: str | None = None,
    hours: float | None = 4.0,
) -> dict:
    nodes = []
    if status is not None:
        nodes.append({"name": status, "field": {"name": "Status"}})
    if hours is not None:
        nodes.append({"number": hours, "field": {"name": "Ore produttive"}})
    if sprint is not None:
        item = {"title": sprint, "field": {"name": "Sprint"}}
        if sprint_start is not None:
            item["startDate"] = sprint_start
        if sprint_duration is not None:
            item["duration"] = sprint_duration
        nodes.append(item)
    if role is not None:
        nodes.append({"name": role, "field": {"name": "Ruolo"}})
    return {"nodes": nodes}


def make_draft_node(
    title: str = "Verifica pr #78",
    assignees: list[str] | None = None,
    **field_kwargs,
) -> dict:
    return {
        "fieldValues": make_field_values(**field_kwargs),
        "content": {
            "__typename": "DraftIssue",
            "title": title,
            "assignees": {"nodes": [{"login": u} for u in (assignees or ["dan3Nuz"])]},
        },
    }


def make_issue_node(
    title: str,
    *,
    number: int = 110,
    state: str = "CLOSED",
    labels: list[str] | None = None,
    assignees: list[str] | None = None,
    **field_kwargs,
) -> dict:
    return {
        "fieldValues": make_field_values(**field_kwargs),
        "content": {
            "__typename": "Issue",
            "number": number,
            "title": title,
            "state": state,
            "url": f"https://github.com/On-By-One-Team/On-By-One.github.io/issues/{number}",
            "assignees": {"nodes": [{"login": u} for u in (assignees or ["dan3Nuz"])]},
            "labels": {"nodes": [{"name": lbl} for lbl in (labels or [])]},
        },
    }


class FetchDashboardDataTests(unittest.TestCase):
    def setUp(self):
        self.config = fetch_dashboard_data.load_config()

    def test_pre_sprint_one_issues_are_completely_ignored(self):
        candidatura_dates = make_issue_node(
            "Valutazione capitolati",
            number=10,
            labels=["analysis"],
            sprint="Sprint 1",
            sprint_start="2026-10-26",
            sprint_duration=14,
            hours=5.0,
        )
        self.assertEqual(
            fetch_dashboard_data.parse_project_item(candidatura_dates, self.config),
            ([], None),
        )

        sprint_zero = make_issue_node(
            "Setup iniziale",
            number=11,
            labels=["administration"],
            sprint="Sprint 0",
            sprint_start="2026-11-02",
            sprint_duration=7,
            hours=2.0,
        )
        self.assertEqual(
            fetch_dashboard_data.parse_project_item(sprint_zero, self.config),
            ([], None),
        )

        candidatura_name = make_issue_node(
            "Lettera presentazione",
            number=12,
            labels=["representative"],
            sprint="Candidatura",
            sprint_start="2026-11-02",
            sprint_duration=7,
            hours=2.0,
        )
        self.assertEqual(
            fetch_dashboard_data.parse_project_item(candidatura_name, self.config),
            ([], None),
        )

        no_sprint_anywhere = make_issue_node(
            "Vecchia issue pre-sprint",
            number=13,
            labels=["analysis"],
            sprint=None,
            hours=2.0,
        )
        self.assertEqual(
            fetch_dashboard_data.parse_project_item(no_sprint_anywhere, self.config),
            ([], "no_sprint"),
        )

    def test_verifica_pr_draft_issue_uses_sprint_field_without_brackets(self):
        node = make_draft_node(
            "Verifica pr #78",
            assignees=["dan3Nuz"],
            sprint="Sprint 1",
            sprint_start="2026-11-09",
            sprint_duration=14,
            hours=0.5,
        )
        entries, skip = fetch_dashboard_data.parse_project_item(node, self.config)
        self.assertIsNone(skip)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["role"], "verification")
        self.assertEqual(entries[0]["sprint"], "Sprint 1")
        self.assertEqual(entries[0]["sprint_number"], 1)
        self.assertEqual(entries[0]["sprint_duration_days"], 14)

    def test_multi_sprint_draft_issue_supports_all_roles_and_optional_sprint_tag(self):
        cases = [
            ("[Responsabile] Coordinamento #101", "representative"),
            ("[Amministratore] Workflow #102", "administration"),
            ("[Analista] Casi d'uso #105", "analysis"),
            ("[design] Architettura #106", "design"),
            ("(Programmatore) Client MCP #141", "development"),
            ("[Verificatore] Revisione PR #140", "verification"),
        ]
        for title, expected_role in cases:
            with self.subTest(title=title):
                node = make_draft_node(
                    title,
                    assignees=["simonegiuliano"],
                    sprint="Sprint 3",
                    sprint_start="2026-12-14",
                    sprint_duration=7,
                    hours=3.5,
                )
                entries, skip = fetch_dashboard_data.parse_project_item(node, self.config)
                self.assertIsNone(skip)
                self.assertEqual(entries[0]["role"], expected_role)
                self.assertEqual(entries[0]["sprint_number"], 3)
                self.assertEqual(entries[0]["hours"], 3.5)

        field_role_draft = make_draft_node(
            "Lavoro Sprint 3 su #150",
            assignees=["FedeEdu"],
            sprint="Sprint 3",
            sprint_start="2026-12-14",
            sprint_duration=7,
            role="Programmatore",
            hours=4.0,
        )
        entries, skip = fetch_dashboard_data.parse_project_item(
            field_role_draft, self.config
        )
        self.assertIsNone(skip)
        self.assertEqual(entries[0]["role"], "development")

        tag_sprint_fallback = make_draft_node(
            "[Analista, sprint-3] #105 - parte 1",
            assignees=["ballasa"],
            sprint=None,
            hours=2.5,
        )
        entries, skip = fetch_dashboard_data.parse_project_item(
            tag_sprint_fallback, self.config
        )
        self.assertIsNone(skip)
        self.assertEqual(entries[0]["role"], "analysis")
        self.assertEqual(entries[0]["sprint_number"], 3)

    def test_sprint_field_wins_over_label_and_label_works_as_fallback(self):
        both = make_issue_node(
            "Issue spostata a Sprint 3",
            labels=["analysis", "sprint-2"],
            sprint="Sprint 3",
            sprint_start="2026-12-07",
            sprint_duration=7,
            hours=3.0,
        )
        entries, skip = fetch_dashboard_data.parse_project_item(both, self.config)
        self.assertIsNone(skip)
        self.assertEqual(entries[0]["sprint"], "Sprint 3")
        self.assertEqual(entries[0]["sprint_number"], 3)

        only_label = make_issue_node(
            "Issue vecchia solo con label",
            labels=["administration", "sprint-1"],
            sprint=None,
            hours=2.0,
        )
        entries, skip = fetch_dashboard_data.parse_project_item(only_label, self.config)
        self.assertIsNone(skip)
        self.assertEqual(entries[0]["sprint"], "Sprint 1")
        self.assertEqual(entries[0]["sprint_number"], 1)

    def test_schedule_adapts_dynamically_when_sprint_is_lengthened(self):
        # Con la configurazione reale: Sprint 1 = 2 sett. [1, 2], Sprint 2 = 3 sett. [3, 4, 5]
        # (2 sett. Blocco 1 + 1 sett. Blocco 2 -> 62 + 30 = 92 h), Sprint 3 = [6], ..., Sprint 17 = [20].
        entries = [
            {"sprint_number": 1, "sprint_start": "2026-11-09", "sprint_duration_days": 14},
            {"sprint_number": 2, "sprint_start": "2026-11-23", "sprint_duration_days": 21},
            {"sprint_number": 3, "sprint_start": "2026-12-14", "sprint_duration_days": 7},
        ]
        schedule = fetch_dashboard_data.build_sprint_schedule(self.config, entries)
        by_num = {s["number"]: s for s in schedule}

        self.assertEqual(by_num[1]["weeks"], [1, 2])
        self.assertEqual(by_num[1]["role_cycle"], 1)
        self.assertEqual(by_num[2]["weeks"], [3, 4, 5])
        self.assertEqual(by_num[2]["end"], "2026-12-13")
        self.assertEqual(by_num[2]["role_cycle"], 2)
        self.assertEqual(by_num[3]["weeks"], [6])
        self.assertEqual(by_num[3]["start"], "2026-12-14")
        self.assertEqual(by_num[3]["role_cycle"], 3)
        self.assertEqual(by_num[4]["weeks"], [7])
        self.assertEqual(by_num[4]["role_cycle"], 3)
        self.assertEqual(by_num[5]["weeks"], [8])
        self.assertEqual(by_num[5]["role_cycle"], 4)
        self.assertEqual(schedule[-1]["number"], 17)
        self.assertEqual(schedule[-1]["weeks"], [20])
        self.assertEqual(schedule[-1]["end"], "2027-03-28")

        # Verifica che la somma delle ore preventivate di Sprint 2 sia esattamente 62 + 30 = 92 h e EUR 2060
        roles = self.config["roles"]
        s2_hours = sum(
            r["weekly_plan_by_block"][(w - 1) // 4]
            for w in by_num[2]["weeks"]
            for r in roles.values()
        )
        s2_eur = sum(
            r["weekly_plan_by_block"][(w - 1) // 4] * r["hourly_rate"]
            for w in by_num[2]["weeks"]
            for r in roles.values()
        )
        self.assertEqual(s2_hours, 92)
        self.assertEqual(s2_eur, 2060)

        # Se manual_weeks=True viene esplicitamente configurato, prevale comunque sulla durata GitHub
        cfg_manual = json.loads(json.dumps(self.config))
        cfg_manual["sprints"][1]["weeks"] = [3, 4]
        cfg_manual["sprints"][1]["manual_weeks"] = True
        schedule_manual = fetch_dashboard_data.build_sprint_schedule(cfg_manual, entries)
        by_num_manual = {s["number"]: s for s in schedule_manual}
        self.assertEqual(by_num_manual[2]["weeks"], [3, 4])
        self.assertEqual(by_num_manual[3]["weeks"], [5])
        self.assertEqual(by_num_manual[4]["weeks"], [6])

    def test_schedule_role_cycle_handles_mid_project_two_week_exception(self):
        # Anche se uno sprint dura più di una settimana (Sprint 6 = 2 sett.), il turno resta di 2 sprint (S5+S6)
        entries = [
            {"sprint_number": 5, "sprint_start": "2026-12-28", "sprint_duration_days": 7},
            {"sprint_number": 6, "sprint_start": "2027-01-04", "sprint_duration_days": 14},
        ]
        schedule = fetch_dashboard_data.build_sprint_schedule(self.config, entries)
        by_num = {s["number"]: s for s in schedule}

        self.assertEqual(by_num[5]["weeks"], [8])
        self.assertEqual(by_num[5]["role_cycle"], 4)
        self.assertEqual(by_num[6]["weeks"], [9, 10])
        self.assertEqual(by_num[6]["role_cycle"], 4)
        self.assertEqual(by_num[7]["weeks"], [11])
        self.assertEqual(by_num[7]["role_cycle"], 5)

    def test_schedule_supports_custom_role_cycles_override(self):
        cfg_custom = json.loads(json.dumps(self.config))
        cfg_custom["role_cycles"] = [
            {"cycle": 1, "sprints": [1]},
            {"cycle": 2, "sprints": [2]},
            {"cycle": 3, "sprints": [3, 4, 5], "label": "Turno Ponte"},
            {"cycle": 4, "sprints": [6]},
        ]
        schedule = fetch_dashboard_data.build_sprint_schedule(cfg_custom, [])
        by_num = {s["number"]: s for s in schedule}

        self.assertEqual(by_num[3]["role_cycle"], 3)
        self.assertEqual(by_num[5]["role_cycle"], 3)
        self.assertEqual(by_num[5]["role_cycle_label"], "Turno Ponte")
        self.assertEqual(by_num[6]["role_cycle"], 4)
        self.assertEqual(by_num[7]["role_cycle"], 5)
        self.assertEqual(by_num[8]["role_cycle"], 5)

    def test_schedule_handles_scalar_weeks_in_config(self):
        cfg_scalar = dict(self.config)
        cfg_scalar["sprints"] = [
            {"number": 1, "name": "Sprint 1", "weeks": [1, 2], "role_cycle": 1},
            {"number": 2, "name": "Sprint 2", "weeks": 3, "role_cycle": 2},
        ]
        schedule = fetch_dashboard_data.build_sprint_schedule(cfg_scalar, [])
        self.assertEqual(schedule[1]["weeks"], [3])
        self.assertEqual(schedule[2]["weeks"], [4])

    def test_open_issue_ignored_and_multiple_assignees_split(self):
        open_issue = make_issue_node(
            "Issue aperta",
            state="OPEN",
            status="In Progress",
            labels=["analysis"],
            sprint="Sprint 2",
            hours=4.0,
        )
        self.assertEqual(
            fetch_dashboard_data.parse_project_item(open_issue, self.config),
            ([], None),
        )

        shared = make_issue_node(
            "Lavoro in coppia",
            labels=["design"],
            assignees=["ballasa", "Pescatore68"],
            sprint="Sprint 3",
            sprint_start="2026-12-14",
            sprint_duration=7,
            hours=3.0,
        )
        entries, skip = fetch_dashboard_data.parse_project_item(shared, self.config)
        self.assertIsNone(skip)
        self.assertEqual([e["hours"] for e in entries], [1.5, 1.5])

        eighth_hour = make_draft_node(
            "Verifica pr #90",
            assignees=["dan3Nuz"],
            sprint="Sprint 1",
            sprint_start="2026-11-09",
            sprint_duration=14,
            hours=0.125,
        )
        entries_eighth, skip_eighth = fetch_dashboard_data.parse_project_item(
            eighth_hour, self.config
        )
        self.assertIsNone(skip_eighth)
        self.assertEqual(entries_eighth[0]["hours"], 0.125)

        shared_quarter = make_issue_node(
            "Revisione rapida in coppia",
            labels=["verification"],
            assignees=["dan3Nuz", "fantasiapic"],
            sprint="Sprint 1",
            sprint_start="2026-11-09",
            sprint_duration=14,
            hours=0.25,
        )
        entries_q, skip_q = fetch_dashboard_data.parse_project_item(
            shared_quarter, self.config
        )
        self.assertIsNone(skip_q)
        self.assertEqual([e["hours"] for e in entries_q], [0.125, 0.125])

    def test_extract_items_pagination_and_main_output(self):
        page_1 = {
            "organization": {
                "projectV2": {
                    "title": "@On-By-One's Dashboard",
                    "items": {
                        "pageInfo": {"hasNextPage": True, "endCursor": "c2"},
                        "nodes": [
                            make_draft_node(
                                "Verifica pr #78",
                                sprint="Sprint 1",
                                sprint_start="2026-11-09",
                                sprint_duration=14,
                                hours=1.0,
                            )
                        ],
                    },
                }
            }
        }
        page_2 = {
            "organization": {
                "projectV2": {
                    "title": "@On-By-One's Dashboard",
                    "items": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [
                            make_issue_node(
                                "Issue senza sprint",
                                labels=["analysis"],
                                sprint=None,
                                hours=2.0,
                            )
                        ],
                    },
                }
            }
        }
        stderr = io.StringIO()
        with mock.patch.object(
            fetch_dashboard_data, "graphql_request", side_effect=[page_1, page_2]
        ):
            with contextlib.redirect_stderr(stderr):
                _, entries = fetch_dashboard_data.extract_items(self.config, "tok")

        self.assertEqual(len(entries), 1)
        self.assertIn("Issue senza sprint", stderr.getvalue())

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "data.json"
            with (
                mock.patch.object(fetch_dashboard_data, "OUTPUT_PATH", out_path),
                mock.patch.object(sys, "argv", ["fetch-dashboard-data.py", "--mock"]),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                fetch_dashboard_data.main()

            payload = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertTrue(payload["is_mock"])
            self.assertIn("sprints", payload["budget"])
            self.assertEqual(payload["budget"]["sprints"][0]["weeks"], [1, 2])
            self.assertEqual(payload["budget"]["sprints"][1]["weeks"], [3, 4, 5])
            self.assertEqual(payload["budget"]["sprints"][2]["weeks"], [6])
            self.assertTrue(all("week_number" not in e for e in payload["entries"]))

    def test_generate_readme_gauges_uses_sprint_filter_and_ignores_pre_sprint(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            (tmp_root / "website" / "dashboard").mkdir(parents=True)
            (tmp_root / "assets").mkdir(parents=True)
            (tmp_root / "README.md").write_text(
                "<!-- DASHBOARD-SUMMARY:START -->\nold\n<!-- DASHBOARD-SUMMARY:END -->\n",
                encoding="utf-8",
            )
            data_payload = {
                "generated_at": "2026-12-04T18:00:00+00:00",
                "budget": {
                    "project_start_date": "2026-11-09",
                    "total_budget_eur": self.config["total_budget_eur"],
                    "roles": self.config["roles"],
                },
                "entries": [
                    {
                        "role": "analysis",
                        "sprint_number": 1,
                        "sprint_start": "2026-11-09",
                        "hours": 10.0,
                    },
                    {
                        "role": "analysis",
                        "sprint_number": 0,
                        "sprint_start": "2026-11-02",
                        "hours": 99.0,
                    },
                    {
                        "role": "analysis",
                        "sprint_number": 1,
                        "sprint_start": "2026-10-26",
                        "hours": 88.0,
                    },
                ],
            }
            (tmp_root / "website" / "dashboard" / "data.json").write_text(
                json.dumps(data_payload), encoding="utf-8"
            )

            fetch_dashboard_data.generate_readme_gauges(tmp_root)

            svg = (tmp_root / "assets" / "dashboard-kpi.svg").read_text(encoding="utf-8")
            readme = (tmp_root / "README.md").read_text(encoding="utf-8")
            self.assertIn("10.0 h fatte su 620 h preventivate", svg)
            self.assertIn("€ 250 spesi su € 12840 preventivati", svg)
            self.assertIn("04/12/2026 18:00 UTC", readme)

    def test_main_skips_write_when_only_timestamp_or_order_changes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "data.json"
            sample_entries = [
                {
                    "title": "Voce A",
                    "url": None,
                    "issue_number": 1,
                    "member_login": "dan3Nuz",
                    "member_name": "Daniele Nuzzaci",
                    "role": "administration",
                    "sprint": "Sprint 2",
                    "sprint_number": 2,
                    "sprint_start": "2026-11-23",
                    "sprint_duration_days": 21,
                    "hours": 2.0,
                },
                {
                    "title": "Voce B",
                    "url": None,
                    "issue_number": 2,
                    "member_login": "ballasa",
                    "member_name": "Sara Ballardin",
                    "role": "verification",
                    "sprint": "Sprint 2",
                    "sprint_number": 2,
                    "sprint_start": "2026-11-23",
                    "sprint_duration_days": 21,
                    "hours": 1.5,
                },
            ]

            with (
                mock.patch.object(fetch_dashboard_data, "OUTPUT_PATH", out_path),
                mock.patch.object(
                    fetch_dashboard_data,
                    "extract_items",
                    return_value=("@On-By-One's Dashboard", list(sample_entries)),
                ),
                mock.patch.dict("os.environ", {"GH_PROJECT_TOKEN": "tok"}),
                mock.patch.object(sys, "argv", ["fetch-dashboard-data.py"]),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertTrue(fetch_dashboard_data.main())

            first_raw = out_path.read_text(encoding="utf-8")

            # Stessi dati ma in ordine inverso: non deve riscrivere data.json (timestamp preservato)
            with (
                mock.patch.object(fetch_dashboard_data, "OUTPUT_PATH", out_path),
                mock.patch.object(
                    fetch_dashboard_data,
                    "extract_items",
                    return_value=("@On-By-One's Dashboard", list(reversed(sample_entries))),
                ),
                mock.patch.dict("os.environ", {"GH_PROJECT_TOKEN": "tok"}),
                mock.patch.object(sys, "argv", ["fetch-dashboard-data.py"]),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertFalse(fetch_dashboard_data.main())

            self.assertEqual(out_path.read_text(encoding="utf-8"), first_raw)

            # Con --force deve riscrivere anche se i dati sono identici
            with (
                mock.patch.object(fetch_dashboard_data, "OUTPUT_PATH", out_path),
                mock.patch.object(
                    fetch_dashboard_data,
                    "extract_items",
                    return_value=("@On-By-One's Dashboard", list(sample_entries)),
                ),
                mock.patch.dict("os.environ", {"GH_PROJECT_TOKEN": "tok"}),
                mock.patch.object(sys, "argv", ["fetch-dashboard-data.py", "--force"]),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertTrue(fetch_dashboard_data.main())

            # Se cambia un'ora deve rilevare la modifica e riscrivere data.json
            updated_entries = [dict(sample_entries[0], hours=3.0), sample_entries[1]]
            with (
                mock.patch.object(fetch_dashboard_data, "OUTPUT_PATH", out_path),
                mock.patch.object(
                    fetch_dashboard_data,
                    "extract_items",
                    return_value=("@On-By-One's Dashboard", updated_entries),
                ),
                mock.patch.dict("os.environ", {"GH_PROJECT_TOKEN": "tok"}),
                mock.patch.object(sys, "argv", ["fetch-dashboard-data.py"]),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertTrue(fetch_dashboard_data.main())

            updated_payload = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(updated_payload["entries"][0]["hours"], 3.0)


if __name__ == "__main__":
    unittest.main()
