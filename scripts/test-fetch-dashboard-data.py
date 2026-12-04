import contextlib
import importlib.util
import io
import sys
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
    week: str | None = "Settimana 3",
    week_start: str | None = "2026-11-23",
    hours: float | None = 4.0,
    role: str | None = None,
    role_as_text: bool = False,
    sprint: str | None = None,
) -> dict:
    nodes = []
    if status is not None:
        nodes.append({"name": status, "field": {"name": "Status"}})
    if hours is not None:
        nodes.append({"number": hours, "field": {"name": "Ore produttive"}})
    if week is not None:
        nodes.append(
            {"title": week, "startDate": week_start, "field": {"name": "Settimana"}}
        )
    if role is not None:
        key = "text" if role_as_text else "name"
        nodes.append({key: role, "field": {"name": "Ruolo"}})
    if sprint is not None:
        nodes.append({"name": sprint, "field": {"name": "Sprint"}})
    return {"nodes": nodes}


def make_draft_node(
    title: str,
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
        self.aliases = fetch_dashboard_data.build_role_aliases(self.config)

    def test_draft_issue_supports_english_and_italian_role_tags(self):
        cases = [
            ("[representative] Coordinamento #101", "representative"),
            ("[Responsabile] Coordinamento #101", "representative"),
            ("[administration] Setup CI #102", "administration"),
            ("[Amministratore] Setup CI #102", "administration"),
            ("[analysis] Casi d'uso #105 (parte 1)", "analysis"),
            ("[Analista] Casi d'uso #105", "analysis"),
            ("[design] Architettura #106", "design"),
            ("[Progettista] Architettura #106", "design"),
            ("(development) Server MCP #107", "development"),
            ("(Programmatore) Server MCP #107", "development"),
            ("[verification] Controllo #108", "verification"),
            ("[Verificatore] Controllo #108", "verification"),
        ]
        for title, expected_role in cases:
            with self.subTest(title=title):
                entries, skip = fetch_dashboard_data.parse_project_item(
                    make_draft_node(title, assignees=["simonegiuliano"], hours=3.5),
                    self.config,
                    self.aliases,
                )
                self.assertIsNone(skip)
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0]["role"], expected_role)
                self.assertEqual(entries[0]["member_name"], "Simone Giuliano")
                self.assertEqual(entries[0]["hours"], 3.5)
                self.assertEqual(entries[0]["week_number"], 3)

    def test_draft_issue_supports_optional_sprint_tag_and_project_fields(self):
        tagged = make_draft_node(
            "[analysis, sprint-2] Casi d'uso #105",
            assignees=["ballasa"],
            hours=5.0,
        )
        entries, skip = fetch_dashboard_data.parse_project_item(
            tagged, self.config, self.aliases
        )
        self.assertIsNone(skip)
        self.assertEqual(entries[0]["role"], "analysis")
        self.assertEqual(entries[0]["sprint"], "Sprint 2")

        with_fields = make_draft_node(
            "Lavoro settimana 3 su #120",
            assignees=["FedeEdu"],
            hours=4.0,
            role="Programmatore",
            role_as_text=True,
            sprint="Sprint 2",
        )
        entries, skip = fetch_dashboard_data.parse_project_item(
            with_fields, self.config, self.aliases
        )
        self.assertIsNone(skip)
        self.assertEqual(entries[0]["role"], "development")
        self.assertEqual(entries[0]["sprint"], "Sprint 2")

    def test_draft_issue_preserves_verifica_pr_fallback(self):
        node = make_draft_node("Verifica pr #78", assignees=["dan3Nuz"], hours=0.5)
        entries, skip = fetch_dashboard_data.parse_project_item(
            node, self.config, self.aliases
        )
        self.assertIsNone(skip)
        self.assertEqual(entries[0]["role"], "verification")
        self.assertIsNone(entries[0]["sprint"])

    def test_draft_issue_verifier_works_with_unified_tag_without_verifica_pr(self):
        for title in (
            "[Verificatore] Revisione PR #140",
            "[Verificatore] Controllo verbale interno",
            "[verification] Verifica documenti #145",
        ):
            with self.subTest(title=title):
                node = make_draft_node(title, assignees=["fantasiapic"], hours=0.75)
                entries, skip = fetch_dashboard_data.parse_project_item(
                    node, self.config, self.aliases
                )
                self.assertIsNone(skip)
                self.assertEqual(entries[0]["role"], "verification")
                self.assertEqual(entries[0]["hours"], 0.75)

    def test_open_issue_ignored_while_draft_without_done_status_still_included(self):
        open_issue = make_issue_node(
            "Issue in corso",
            state="OPEN",
            status="In Progress",
            labels=["analysis", "sprint-2"],
            hours=4.0,
        )
        entries, skip = fetch_dashboard_data.parse_project_item(
            open_issue, self.config, self.aliases
        )
        self.assertEqual(entries, [])
        self.assertIsNone(skip)

        draft_no_status = make_draft_node(
            "[analysis] Lavoro su issue aperta #117",
            status=None,
            assignees=["alvisegreggio"],
            hours=2.5,
        )
        entries, skip = fetch_dashboard_data.parse_project_item(
            draft_no_status, self.config, self.aliases
        )
        self.assertIsNone(skip)
        self.assertEqual(entries[0]["role"], "analysis")
        self.assertEqual(entries[0]["hours"], 2.5)

    def test_issue_splits_hours_across_multiple_assignees(self):
        node = make_issue_node(
            "Attivita condivisa",
            labels=["design", "sprint-2"],
            assignees=["ballasa", "Pescatore68"],
            hours=3.0,
        )
        entries, skip = fetch_dashboard_data.parse_project_item(
            node, self.config, self.aliases
        )
        self.assertIsNone(skip)
        self.assertEqual(len(entries), 2)
        self.assertEqual([e["hours"] for e in entries], [1.5, 1.5])

    def test_missing_role_or_assignee_reports_skip_reason_and_stderr_warning(self):
        no_role_draft = make_draft_node("Nota generica #105", hours=2.0)
        no_assignee_draft = {
            "fieldValues": make_field_values(hours=2.0),
            "content": {
                "__typename": "DraftIssue",
                "title": "[analysis] Senza assegnatario",
                "assignees": {"nodes": []},
            },
        }
        fake_response = {
            "organization": {
                "projectV2": {
                    "title": "@On-By-One's Dashboard",
                    "items": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [
                            no_role_draft,
                            no_assignee_draft,
                            make_draft_node(
                                "[analysis] Valida #105",
                                assignees=["simonegiuliano"],
                                hours=4.0,
                            ),
                        ],
                    },
                }
            }
        }
        stderr = io.StringIO()
        with mock.patch.object(
            fetch_dashboard_data, "graphql_request", return_value=fake_response
        ):
            with contextlib.redirect_stderr(stderr):
                title, entries = fetch_dashboard_data.extract_items(self.config, "tok")

        self.assertEqual(title, "@On-By-One's Dashboard")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["role"], "analysis")
        err_text = stderr.getvalue()
        self.assertIn("Nota generica #105", err_text)
        self.assertIn("[analysis] Senza assegnatario", err_text)

    def test_draft_inline_sprint_and_filtering_rules(self):
        dash_tagged = make_draft_node(
            "[Analista - Sprint 2] Approfondimento #105",
            assignees=["simonegiuliano"],
            hours=2.0,
        )
        entries, skip = fetch_dashboard_data.parse_project_item(
            dash_tagged, self.config, self.aliases
        )
        self.assertIsNone(skip)
        self.assertEqual(entries[0]["role"], "analysis")
        self.assertEqual(entries[0]["sprint"], "Sprint 2")

        zero_hours = make_draft_node("[analysis] Zero ore", hours=0)
        self.assertEqual(
            fetch_dashboard_data.parse_project_item(zero_hours, self.config, self.aliases),
            ([], None),
        )

        pre_week_one = make_draft_node(
            "[analysis] Candidatura", week="Settimana 0", hours=3.0
        )
        self.assertEqual(
            fetch_dashboard_data.parse_project_item(
                pre_week_one, self.config, self.aliases
            ),
            ([], None),
        )

    def test_extract_items_handles_pagination_and_multi_week_issue_split(self):
        page_1 = {
            "organization": {
                "projectV2": {
                    "title": "@On-By-One's Dashboard",
                    "items": {
                        "pageInfo": {"hasNextPage": True, "endCursor": "cursor-2"},
                        "nodes": [
                            make_draft_node(
                                "[analysis] #105 - Settimana 3",
                                assignees=["ballasa"],
                                week="Settimana 3",
                                week_start="2026-11-23",
                                hours=5.0,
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
                                "Casi d'uso #105",
                                number=105,
                                labels=["analysis", "sprint-2"],
                                assignees=["ballasa"],
                                week="Settimana 4",
                                week_start="2026-11-30",
                                hours=3.0,
                            )
                        ],
                    },
                }
            }
        }

        with mock.patch.object(
            fetch_dashboard_data, "graphql_request", side_effect=[page_1, page_2]
        ) as req_mock:
            _, entries = fetch_dashboard_data.extract_items(self.config, "tok")

        self.assertEqual(req_mock.call_count, 2)
        self.assertEqual(len(entries), 2)
        self.assertEqual(
            [(e["week_number"], e["hours"], e["role"]) for e in entries],
            [(3, 5.0, "analysis"), (4, 3.0, "analysis")],
        )
        self.assertEqual(sum(e["hours"] for e in entries), 8.0)

    def test_main_writes_valid_json_with_mocked_extract(self):
        import json
        import tempfile

        sample_entries = [
            {
                "title": "[development] #118 - parte 1",
                "url": None,
                "issue_number": None,
                "member_login": "FedeEdu",
                "member_name": "Federico Temporin",
                "role": "development",
                "sprint": "Sprint 2",
                "week": "Settimana 3",
                "week_number": 3,
                "week_start": "2026-11-23",
                "hours": 4.0,
            }
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "data.json"
            with (
                mock.patch.object(fetch_dashboard_data, "OUTPUT_PATH", out_path),
                mock.patch.object(
                    fetch_dashboard_data,
                    "extract_items",
                    return_value=("@On-By-One's Dashboard", sample_entries),
                ),
                mock.patch.dict("os.environ", {"GH_PROJECT_TOKEN": "fake-token"}),
                mock.patch.object(sys, "argv", ["fetch-dashboard-data.py"]),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                fetch_dashboard_data.main()

            payload = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertFalse(payload["is_mock"])
            self.assertEqual(payload["entries"], sample_entries)


if __name__ == "__main__":
    unittest.main()
