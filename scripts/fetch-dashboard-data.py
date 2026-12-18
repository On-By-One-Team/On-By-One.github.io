#!/usr/bin/env python3
"""Fetch productive hours from GitHub Projects V2 and build website/dashboard/data.json."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "scripts" / "budget-config.json"
OUTPUT_PATH = ROOT / "website" / "dashboard" / "data.json"
GRAPHQL_URL = "https://api.github.com/graphql"

SPRINT_LABEL_RE = re.compile(r"^sprint-(\d+)$", re.IGNORECASE)
SPRINT_FIELD_RE = re.compile(r"^sprint[-_\s]*(\d+)$", re.IGNORECASE)
INLINE_SPRINT_RE = re.compile(r"\bsprint[-_\s]*(\d+)\b", re.IGNORECASE)
# Fallback retrocompatibile per le Draft Issue storiche "Verifica pr #..." prive di tag [Verificatore]
DRAFT_VERIFICATION_RE = re.compile(r"\bverifica\b.*\bpr\b", re.IGNORECASE)
DRAFT_TAG_GROUP_RE = re.compile(r"\[([^\]]+)\]|\(([^)]+)\)")

QUERY = """
query($org: String!, $number: Int!, $cursor: String) {
  organization(login: $org) {
    projectV2(number: $number) {
      title
      items(first: 100, after: $cursor) {
        pageInfo {
          hasNextPage
          endCursor
        }
        nodes {
          id
          fieldValues(first: 20) {
            nodes {
              ... on ProjectV2ItemFieldSingleSelectValue {
                name
                field { ... on ProjectV2FieldCommon { name } }
              }
              ... on ProjectV2ItemFieldTextValue {
                text
                field { ... on ProjectV2FieldCommon { name } }
              }
              ... on ProjectV2ItemFieldNumberValue {
                number
                field { ... on ProjectV2FieldCommon { name } }
              }
              ... on ProjectV2ItemFieldIterationValue {
                title
                startDate
                duration
                field { ... on ProjectV2FieldCommon { name } }
              }
            }
          }
          content {
            __typename
            ... on Issue {
              number
              title
              state
              url
              assignees(first: 10) { nodes { login } }
              labels(first: 20) { nodes { name } }
            }
            ... on PullRequest {
              number
              title
              state
              url
              assignees(first: 10) { nodes { login } }
              labels(first: 20) { nodes { name } }
            }
            ... on DraftIssue {
              title
              assignees(first: 10) { nodes { login } }
            }
          }
        }
      }
    }
  }
}
"""


def load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def graphql_request(token: str, variables: dict) -> dict:
    payload = json.dumps({"query": QUERY, "variables": variables}).encode("utf-8")
    req = urllib.request.Request(
        GRAPHQL_URL,
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "On-By-One-Dashboard",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Errore HTTP {exc.code} da GitHub GraphQL: {body}") from exc

    if data.get("errors"):
        raise RuntimeError(f"Errore GraphQL: {json.dumps(data['errors'], indent=2)}")
    return data["data"]


def build_role_aliases(config: dict) -> dict[str, str]:
    """Map canonical role keys and localized labels (lowercased) to canonical role keys."""
    aliases: dict[str, str] = {}
    for role_key, role_cfg in config["roles"].items():
        aliases[role_key.lower()] = role_key
        label = (role_cfg.get("label") or "").strip().lower()
        if label:
            aliases[label] = role_key
    return aliases


def parse_sprint_number(raw_value: str | None, *, strict_label: bool = False) -> int | None:
    if not raw_value:
        return None
    pattern = SPRINT_LABEL_RE if strict_label else SPRINT_FIELD_RE
    match = pattern.match(raw_value.strip())
    return int(match.group(1)) if match else None


def parse_draft_tags(title: str, role_aliases: dict[str, str]) -> tuple[str | None, int | None]:
    """Extract optional role and sprint number from tags like [Analista] or [analysis, sprint-3] in a draft title."""
    role: str | None = None
    sprint_number: int | None = None

    for match in DRAFT_TAG_GROUP_RE.finditer(title or ""):
        raw_group = (match.group(1) or match.group(2) or "").strip()
        if not raw_group:
            continue

        for part in re.split(r"[,;|/]+", raw_group):
            cleaned = part.strip()
            if not cleaned:
                continue
            low = cleaned.lower()
            if role is None and low in role_aliases:
                role = role_aliases[low]
                continue
            if sprint_number is None:
                parsed_sprint = parse_sprint_number(cleaned)
                if parsed_sprint is not None:
                    sprint_number = parsed_sprint
                    continue
            for token in cleaned.split():
                tok_low = token.lower()
                if role is None and tok_low in role_aliases:
                    role = role_aliases[tok_low]
                elif sprint_number is None:
                    parsed_sprint = parse_sprint_number(token)
                    if parsed_sprint is not None:
                        sprint_number = parsed_sprint
            if sprint_number is None:
                inline_match = INLINE_SPRINT_RE.search(cleaned)
                if inline_match:
                    sprint_number = int(inline_match.group(1))

    return role, sprint_number


def parse_project_item(
    node: dict,
    config: dict,
    role_aliases: dict[str, str] | None = None,
) -> tuple[list[dict], str | None]:
    """Convert a GitHub Project item node into dashboard entries or a skip reason."""
    content = node.get("content")
    if not content:
        return [], None

    fields_cfg = config["fields"]
    sprint_field_name = fields_cfg.get("sprint", "Sprint")
    role_field_name = fields_cfg.get("role", "Ruolo")
    project_start_date = config.get("project_start_date", "2026-11-09")
    known_roles = set(config["roles"].keys())
    if role_aliases is None:
        role_aliases = build_role_aliases(config)
    members_map = config["members"]

    status = None
    raw_sprint_field = None
    sprint_number = None
    sprint_start = None
    sprint_duration_days = None
    field_role = None
    hours = 0.0

    for fv in node.get("fieldValues", {}).get("nodes", []):
        field_name = (fv.get("field") or {}).get("name")
        if not field_name:
            continue
        if field_name == fields_cfg["status"] and "name" in fv:
            status = fv["name"]
        elif field_name == fields_cfg["hours"] and fv.get("number") is not None:
            hours = float(fv["number"])
        elif field_name == sprint_field_name:
            raw_sprint = fv.get("title") or fv.get("name") or fv.get("text")
            if raw_sprint:
                raw_sprint_field = raw_sprint.strip()
                sprint_number = parse_sprint_number(raw_sprint_field)
            if fv.get("startDate"):
                sprint_start = fv["startDate"]
            if fv.get("duration") is not None:
                sprint_duration_days = int(fv["duration"])
        elif field_name == role_field_name:
            raw_role = (fv.get("name") or fv.get("text") or "").strip().lower()
            if raw_role in role_aliases:
                field_role = role_aliases[raw_role]

    if hours <= 0:
        return [], None

    # Ignora esplicitamente qualsiasi voce precedente al primo sprint (es. Candidatura / Sprint 0)
    if sprint_start and project_start_date and sprint_start < project_start_date:
        return [], None
    if raw_sprint_field is not None and (sprint_number is None or sprint_number < 1):
        return [], None

    is_draft = content.get("__typename") == "DraftIssue"
    if not is_draft and status != fields_cfg["done_value"] and content.get("state") != "CLOSED":
        return [], None

    labels = [lbl["name"] for lbl in (content.get("labels") or {}).get("nodes", [])]
    label_sprint_number = None
    role = None
    for lbl in labels:
        low = lbl.lower()
        parsed_lbl_sprint = parse_sprint_number(low, strict_label=True)
        if parsed_lbl_sprint is not None:
            label_sprint_number = parsed_lbl_sprint
        elif low in known_roles:
            role = low

    title = content.get("title", "Senza titolo")
    tag_role, tag_sprint_number = parse_draft_tags(title, role_aliases) if is_draft else (None, None)

    # Fallback transitorio alle vecchie label sprint-X (o al tag della draft) se il campo Sprint in board manca
    if sprint_number is None:
        sprint_number = label_sprint_number if label_sprint_number is not None else tag_sprint_number

    if sprint_number is None or sprint_number < 1:
        return [], "no_sprint"

    if is_draft and role is None:
        if field_role is not None:
            role = field_role
        elif tag_role is not None:
            role = tag_role
        elif DRAFT_VERIFICATION_RE.search(title):
            role = "verification"

    if role is None:
        return [], "no_role"

    assignees = [a["login"] for a in (content.get("assignees") or {}).get("nodes", [])]
    if not assignees:
        return [], "no_assignee"

    sprint_label = f"Sprint {sprint_number}"
    split_hours = round(hours / len(assignees), 4)
    item_entries = [
        {
            "title": title,
            "url": content.get("url"),
            "issue_number": content.get("number"),
            "member_login": login,
            "member_name": members_map.get(login, login),
            "role": role,
            "sprint": sprint_label,
            "sprint_number": sprint_number,
            "sprint_start": sprint_start,
            "sprint_duration_days": sprint_duration_days,
            "hours": split_hours,
        }
        for login in assignees
    ]
    return item_entries, None


def build_sprint_schedule(config: dict, entries: list[dict]) -> list[dict]:
    """Build ordered sprint schedule combining config defaults, GitHub Iteration dates, and 1-week defaults."""
    project_weeks = int(config.get("project_weeks", 20))
    project_start = date.fromisoformat(config.get("project_start_date", "2026-11-09"))

    configured: dict[int, dict] = {
        int(s["number"]): dict(s) for s in config.get("sprints", []) if s.get("number")
    }
    observed: dict[int, dict] = {}
    for entry in entries:
        num = entry.get("sprint_number")
        if not num or num < 1:
            continue
        obs = observed.setdefault(num, {"start": None, "duration_days": None})
        if entry.get("sprint_start") and not obs["start"]:
            obs["start"] = entry["sprint_start"]
        if entry.get("sprint_duration_days") and not obs["duration_days"]:
            obs["duration_days"] = int(entry["sprint_duration_days"])

    max_explicit = max([0, *configured.keys(), *observed.keys()])
    schedule: list[dict] = []
    last_covered_week = 0
    last_end_dt = project_start - timedelta(days=1)
    num = 1

    while num <= max_explicit or last_covered_week < project_weeks:
        cfg = configured.get(num, {})
        obs = observed.get(num, {})
        manual_weeks = bool(cfg.get("manual_weeks"))

        start_str = obs.get("start") or cfg.get("start")
        duration_days = obs.get("duration_days")
        weeks: list[int] | None = None
        fallback_start_dt = last_end_dt + timedelta(days=1)

        if not manual_weeks and duration_days:
            start_week = last_covered_week + 1
            num_weeks = max(1, round(duration_days / 7))
            weeks = list(range(start_week, start_week + num_weeks))
            start_dt = date.fromisoformat(start_str) if start_str else fallback_start_dt
            start_str = start_dt.isoformat()
            end_str = (start_dt + timedelta(days=duration_days - 1)).isoformat()
        elif cfg.get("weeks") is not None:
            raw_weeks = cfg["weeks"]
            weeks = (
                [int(raw_weeks)]
                if isinstance(raw_weeks, int)
                else [int(w) for w in raw_weeks]
            )
            if not manual_weeks and weeks and min(weeks) <= last_covered_week:
                start_week = last_covered_week + 1
                weeks = list(range(start_week, start_week + len(weeks)))
            start_dt = date.fromisoformat(start_str) if start_str else fallback_start_dt
            start_str = start_dt.isoformat()
            if obs.get("start") and duration_days:
                end_str = (start_dt + timedelta(days=duration_days - 1)).isoformat()
            else:
                end_str = cfg.get("end") or (
                    start_dt + timedelta(days=len(weeks) * 7 - 1)
                ).isoformat()
        else:
            start_week = last_covered_week + 1
            weeks = [start_week]
            start_dt = date.fromisoformat(start_str) if start_str else fallback_start_dt
            start_str = start_dt.isoformat()
            end_str = cfg.get("end") or (start_dt + timedelta(days=6)).isoformat()

        last_covered_week = max(last_covered_week, max(weeks))
        last_end_dt = date.fromisoformat(end_str)
        schedule.append(
            {
                "number": num,
                "name": cfg.get("name") or f"Sprint {num}",
                "weeks": weeks,
                "start": start_str,
                "end": end_str,
                "explicit_role_cycle": cfg.get("role_cycle"),
            }
        )
        num += 1

    # Assegna i cicli di rotazione ruoli: usa role_cycles/role_cycle espliciti se presenti,
    # altrimenti raggruppa automaticamente ogni role_sprints_per_cycle sprint (default: 2 sprint).
    sprints_per_cycle = max(1, int(config.get("role_sprints_per_cycle", 2)))
    cycle_from_list: dict[int, int] = {}
    cycle_labels: dict[int, str] = {}
    for idx, rc in enumerate(config.get("role_cycles", []), start=1):
        c_num = int(rc.get("cycle") or idx)
        if rc.get("label"):
            cycle_labels[c_num] = str(rc["label"])
        for sp_num in rc.get("sprints", []):
            cycle_from_list[int(sp_num)] = c_num

    max_assigned_cycle = 0
    current_auto_cycle = 1
    sprints_in_auto_cycle = 0

    for item in schedule:
        explicit_from_sprint = item.pop("explicit_role_cycle", None)
        explicit = cycle_from_list.get(item["number"])
        if explicit is None and explicit_from_sprint is not None:
            explicit = int(explicit_from_sprint)

        if explicit is not None:
            item["role_cycle"] = int(explicit)
            if item["role_cycle"] in cycle_labels:
                item["role_cycle_label"] = cycle_labels[item["role_cycle"]]
            max_assigned_cycle = max(max_assigned_cycle, item["role_cycle"])
            sprints_in_auto_cycle = 0
            continue

        if sprints_in_auto_cycle == 0:
            current_auto_cycle = max_assigned_cycle + 1
        item["role_cycle"] = current_auto_cycle
        max_assigned_cycle = max(max_assigned_cycle, current_auto_cycle)
        sprints_in_auto_cycle += 1
        if sprints_in_auto_cycle >= sprints_per_cycle:
            sprints_in_auto_cycle = 0

    return schedule


def extract_items(config: dict, token: str) -> tuple[str, list[dict]]:
    org = config["org"]
    number = config["project_number"]
    role_aliases = build_role_aliases(config)

    cursor = None
    project_title = "Rendicontazione ore"
    entries: list[dict] = []
    skipped_no_role: list[str] = []
    skipped_no_sprint: list[str] = []
    skipped_no_assignee: list[str] = []

    while True:
        data = graphql_request(token, {"org": org, "number": number, "cursor": cursor})
        project = data["organization"]["projectV2"]
        if not project:
            raise RuntimeError(f"Project #{number} non trovato nell'organizzazione {org}.")
        project_title = project["title"]

        items = project["items"]
        for node in items["nodes"]:
            item_entries, skip_reason = parse_project_item(node, config, role_aliases)
            title = (node.get("content") or {}).get("title", "Senza titolo")
            if skip_reason == "no_sprint":
                skipped_no_sprint.append(title)
            elif skip_reason == "no_role":
                skipped_no_role.append(title)
            elif skip_reason == "no_assignee":
                skipped_no_assignee.append(title)
            else:
                entries.extend(item_entries)

        if not items["pageInfo"]["hasNextPage"]:
            break
        cursor = items["pageInfo"]["endCursor"]

    if skipped_no_sprint:
        print(
            f"Avviso: ignorate {len(skipped_no_sprint)} voci senza campo Sprint valido: {', '.join(skipped_no_sprint)}",
            file=sys.stderr,
        )
    if skipped_no_role:
        print(
            f"Avviso: ignorate {len(skipped_no_role)} voci con ore ma senza label di ruolo: {', '.join(skipped_no_role)}",
            file=sys.stderr,
        )
    if skipped_no_assignee:
        print(
            f"Avviso: ignorate {len(skipped_no_assignee)} voci con ore ma senza assegnatario: {', '.join(skipped_no_assignee)}",
            file=sys.stderr,
        )

    return project_title, entries


def mock_entries(config: dict) -> list[dict]:
    """Dati di esempio su 4 sprint (2 bisettimanali + 2 settimanali) con rotazione ruoli ogni 2 settimane."""
    return [
        # Sprint 1 (2 settimane, Turno ruoli 1)
        {"title": "Stesura bozza Analisi dei Requisiti", "url": None, "issue_number": 62, "member_login": "simonegiuliano", "member_name": "Simone Giuliano", "role": "analysis", "sprint": "Sprint 1", "sprint_number": 1, "sprint_start": "2026-11-09", "sprint_duration_days": 14, "hours": 7.5},
        {"title": "Casi d'uso autenticazione", "url": None, "issue_number": 97, "member_login": "ballasa", "member_name": "Sara Ballardin", "role": "analysis", "sprint": "Sprint 1", "sprint_number": 1, "sprint_start": "2026-11-09", "sprint_duration_days": 14, "hours": 6.5},
        {"title": "Casi d'uso struttura impianto", "url": None, "issue_number": 105, "member_login": "Pescatore68", "member_name": "Shuhui Chen", "role": "analysis", "sprint": "Sprint 1", "sprint_number": 1, "sprint_start": "2026-11-09", "sprint_duration_days": 14, "hours": 5.5},
        {"title": "Setup CI/CD e repository", "url": None, "issue_number": 40, "member_login": "FedeEdu", "member_name": "Federico Temporin", "role": "administration", "sprint": "Sprint 1", "sprint_number": 1, "sprint_start": "2026-11-09", "sprint_duration_days": 14, "hours": 10.0},
        {"title": "Coordinamento sprint 1", "url": None, "issue_number": 51, "member_login": "alvisegreggio", "member_name": "Alvise Greggio", "role": "representative", "sprint": "Sprint 1", "sprint_number": 1, "sprint_start": "2026-11-09", "sprint_duration_days": 14, "hours": 9.0},
        {"title": "Verifica pr #78", "url": None, "issue_number": None, "member_login": "dan3Nuz", "member_name": "Daniele Nuzzaci", "role": "verification", "sprint": "Sprint 1", "sprint_number": 1, "sprint_start": "2026-11-09", "sprint_duration_days": 14, "hours": 5.0},
        {"title": "Verifica struttura documenti", "url": None, "issue_number": 70, "member_login": "fantasiapic", "member_name": "Tommaso Zorzetto", "role": "verification", "sprint": "Sprint 1", "sprint_number": 1, "sprint_start": "2026-11-09", "sprint_duration_days": 14, "hours": 4.0},
        # Sprint 2 (3 settimane, Turno ruoli 2)
        {"title": "Implementazione cruscotto ore", "url": None, "issue_number": 135, "member_login": "simonegiuliano", "member_name": "Simone Giuliano", "role": "administration", "sprint": "Sprint 2", "sprint_number": 2, "sprint_start": "2026-11-23", "sprint_duration_days": 21, "hours": 8.0},
        {"title": "Architettura connettore KNX", "url": None, "issue_number": 136, "member_login": "ballasa", "member_name": "Sara Ballardin", "role": "representative", "sprint": "Sprint 2", "sprint_number": 2, "sprint_start": "2026-11-23", "sprint_duration_days": 21, "hours": 6.0},
        {"title": "Analisi requisiti estesa", "url": None, "issue_number": 137, "member_login": "alvisegreggio", "member_name": "Alvise Greggio", "role": "analysis", "sprint": "Sprint 2", "sprint_number": 2, "sprint_start": "2026-11-23", "sprint_duration_days": 21, "hours": 9.0},
        {"title": "Automazione registro modifiche", "url": None, "issue_number": 110, "member_login": "dan3Nuz", "member_name": "Daniele Nuzzaci", "role": "administration", "sprint": "Sprint 2", "sprint_number": 2, "sprint_start": "2026-11-23", "sprint_duration_days": 21, "hours": 5.0},
        {"title": "Verifica Analisi dei Requisiti", "url": None, "issue_number": 139, "member_login": "Pescatore68", "member_name": "Shuhui Chen", "role": "verification", "sprint": "Sprint 2", "sprint_number": 2, "sprint_start": "2026-11-23", "sprint_duration_days": 21, "hours": 6.0},
        # Sprint 3 (1 settimana, Turno ruoli 3)
        {"title": "Studio server MCP", "url": None, "issue_number": 141, "member_login": "dan3Nuz", "member_name": "Daniele Nuzzaci", "role": "development", "sprint": "Sprint 3", "sprint_number": 3, "sprint_start": "2026-12-14", "sprint_duration_days": 7, "hours": 5.0},
        {"title": "Progettazione adattatore KNX", "url": None, "issue_number": 142, "member_login": "ballasa", "member_name": "Sara Ballardin", "role": "design", "sprint": "Sprint 3", "sprint_number": 3, "sprint_start": "2026-12-14", "sprint_duration_days": 7, "hours": 4.5},
        {"title": "Coordinamento sprint 3", "url": None, "issue_number": 143, "member_login": "Pescatore68", "member_name": "Shuhui Chen", "role": "representative", "sprint": "Sprint 3", "sprint_number": 3, "sprint_start": "2026-12-14", "sprint_duration_days": 7, "hours": 4.0},
        {"title": "Verifica pr #141", "url": None, "issue_number": None, "member_login": "FedeEdu", "member_name": "Federico Temporin", "role": "verification", "sprint": "Sprint 3", "sprint_number": 3, "sprint_start": "2026-12-14", "sprint_duration_days": 7, "hours": 3.0},
        # Sprint 4 (1 settimana, stesso Turno ruoli 3!)
        {"title": "Prototipo client MCP", "url": None, "issue_number": 144, "member_login": "dan3Nuz", "member_name": "Daniele Nuzzaci", "role": "development", "sprint": "Sprint 4", "sprint_number": 4, "sprint_start": "2026-12-21", "sprint_duration_days": 7, "hours": 5.5},
        {"title": "Specifiche interfaccia API", "url": None, "issue_number": 145, "member_login": "ballasa", "member_name": "Sara Ballardin", "role": "design", "sprint": "Sprint 4", "sprint_number": 4, "sprint_start": "2026-12-21", "sprint_duration_days": 7, "hours": 4.0},
        {"title": "Verifica prototipo MCP", "url": None, "issue_number": 146, "member_login": "FedeEdu", "member_name": "Federico Temporin", "role": "verification", "sprint": "Sprint 4", "sprint_number": 4, "sprint_start": "2026-12-21", "sprint_duration_days": 7, "hours": 4.0},
    ]


def _canonical_entry_key(entry: dict) -> str:
    return json.dumps(entry, sort_keys=True, ensure_ascii=False)


def _semantic_payload(payload: dict) -> dict:
    """Return payload without volatile timestamp and with canonical entry order."""
    entries = payload.get("entries")
    canonical_entries = (
        sorted(entries, key=_canonical_entry_key) if isinstance(entries, list) else entries
    )
    return {
        "is_mock": payload.get("is_mock"),
        "project_title": payload.get("project_title"),
        "budget": payload.get("budget"),
        "members": payload.get("members"),
        "entries": canonical_entries,
    }


def _has_semantic_changes(output_path: Path, new_payload: dict) -> bool:
    if not output_path.exists():
        return True
    try:
        existing_payload = json.loads(output_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return True
    if not isinstance(existing_payload, dict):
        return True
    return _semantic_payload(existing_payload) != _semantic_payload(new_payload)


def main() -> bool:
    parser = argparse.ArgumentParser(description="Genera i dati JSON per il cruscotto.")
    parser.add_argument("--mock", action="store_true", help="Genera dati di esempio senza chiamare GitHub API.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Rigenera data.json anche se i dati non sono cambiati.",
    )
    args = parser.parse_args()

    config = load_config()
    if args.mock:
        project_title = "Rendicontazione ore (Dati di esempio)"
        entries = mock_entries(config)
    else:
        token = os.environ.get("GH_PROJECT_TOKEN") or os.environ.get("GITHUB_TOKEN")
        if not token:
            sys.exit("Errore: imposta la variabile d'ambiente GH_PROJECT_TOKEN (con permesso read:project).")
        project_title, entries = extract_items(config, token)

    sprints = build_sprint_schedule(config, entries)

    output = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "is_mock": args.mock,
        "project_title": project_title,
        "budget": {
            "project_weeks": config["project_weeks"],
            "project_start_date": config.get("project_start_date", "2026-11-09"),
            "role_sprints_per_cycle": config.get("role_sprints_per_cycle", 2),
            "target_hours_per_member": config["target_hours_per_member"],
            "max_hours_per_member": config.get("max_hours_per_member", 95),
            "total_budget_eur": config["total_budget_eur"],
            "sprints": sprints,
            "roles": config["roles"],
        },
        "members": config["members"],
        "entries": entries,
    }

    if not args.force and not _has_semantic_changes(OUTPUT_PATH, output):
        print(f"Nessuna modifica nei dati del cruscotto ({len(entries)} voci invariate).")
        return False

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Salvato {OUTPUT_PATH} ({len(entries)} voci).")
    return True

def _gauge_color(pct: float) -> str:
    if pct > 100:
        return "#dc2626"
    if pct >= 85:
        return "#d97706"
    return "#5d3a9b"


def _render_gauge_card(
    x: int,
    title: str,
    pct: float,
    subtitle: str,
) -> str:
    import math

    cx = x + 180
    cy = 142
    r = 72
    circ = math.pi * r
    clamped = max(0.0, min(100.0, pct))
    color = _gauge_color(pct)

    # Arco di progresso (semicerchio superiore da sinistra a destra)
    arc_path = f"M {cx - r} {cy} A {r} {r} 0 0 1 {cx + r} {cy}"
    progress_svg = ""
    if clamped > 0:
        filled = (clamped / 100.0) * circ
        progress_svg = (
            f'<path d="{arc_path}" fill="none" stroke="{color}" '
            f'stroke-width="18" stroke-linecap="butt" '
            f'stroke-dasharray="{filled:.2f} {circ:.2f}" />'
        )

    # Lancetta tachimetro (0% a sinistra, 50% in alto, 100% a destra)
    angle = math.pi + (clamped / 100.0) * math.pi
    dx, dy = math.cos(angle), math.sin(angle)
    needle_len = 76
    bw = 4.5
    tip_x, tip_y = cx + dx * needle_len, cy + dy * needle_len
    b1_x, b1_y = cx - dy * bw, cy + dx * bw
    b2_x, b2_y = cx + dy * bw, cy - dx * bw

    return f"""
  <g>
    <rect x="{x}" y="10" width="360" height="215" rx="14" fill="#ffffff" stroke="#e2e8f0" stroke-width="1.5" />
    <text x="{cx}" y="38" text-anchor="middle" font-size="12" font-weight="700" fill="#64748b" letter-spacing="0.8">{title}</text>
    <path d="{arc_path}" fill="none" stroke="#e2e8f0" stroke-width="18" stroke-linecap="butt" />
    {progress_svg}
    <polygon points="{b1_x:.1f},{b1_y:.1f} {tip_x:.1f},{tip_y:.1f} {b2_x:.1f},{b2_y:.1f}" fill="#1e293b" />
    <circle cx="{cx}" cy="{cy}" r="6.5" fill="#1e293b" />
    <circle cx="{cx}" cy="{cy}" r="2.8" fill="#ffffff" />
    <text x="{cx - r}" y="{cy + 16}" text-anchor="middle" font-size="10" font-weight="600" fill="#64748b">0%</text>
    <text x="{cx + r}" y="{cy + 16}" text-anchor="middle" font-size="10" font-weight="600" fill="#64748b">100%</text>
    <text x="{cx}" y="{cy + 44}" text-anchor="middle" font-size="26" font-weight="700" fill="{color}">{pct:.1f}%</text>
    <text x="{cx}" y="{cy + 66}" text-anchor="middle" font-size="12" fill="#475569">{subtitle}</text>
  </g>"""


def generate_readme_gauges(root: Path | None = None) -> None:
    import json
    import re
    from datetime import datetime
    from pathlib import Path

    root = root or Path(__file__).resolve().parent.parent
    data_path = root / "website" / "dashboard" / "data.json"
    svg_path = root / "assets" / "dashboard-kpi.svg"
    readme_path = root / "README.md"

    raw = json.loads(data_path.read_text(encoding="utf-8"))
    budget = raw["budget"]
    roles = budget["roles"]
    project_start = budget.get("project_start_date", "2026-11-09")
    valid_entries = [
        e for e in raw.get("entries", [])
        if e.get("role") in roles
        and (e.get("sprint_number") or 0) >= 1
        and (not e.get("sprint_start") or e["sprint_start"] >= project_start)
    ]

    total_planned_hours = sum(r["total_hours"] for r in roles.values())
    total_actual_hours = sum(e["hours"] for e in valid_entries)
    total_actual_cost = sum(
        e["hours"] * roles[e["role"]]["hourly_rate"] for e in valid_entries
    )
    total_budget_eur = budget["total_budget_eur"]

    hours_pct = (total_actual_hours / total_planned_hours * 100.0) if total_planned_hours > 0 else 0.0
    cost_pct = (total_actual_cost / total_budget_eur * 100.0) if total_budget_eur > 0 else 0.0

    hours_card = _render_gauge_card(
        x=10,
        title="AVANZAMENTO ORE",
        pct=hours_pct,
        subtitle=f"{total_actual_hours:.1f} h fatte su {total_planned_hours:.0f} h preventivate",
    )
    cost_card = _render_gauge_card(
        x=390,
        title="CONSUMO BUDGET",
        pct=cost_pct,
        subtitle=f"€ {total_actual_cost:.0f} spesi su € {total_budget_eur:.0f} preventivati",
    )

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 760 235" width="760" height="235" role="img" aria-label="Avanzamento ore e consumo budget del progetto">
  <style>
    text {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; }}
  </style>
  {hours_card}
  {cost_card}
</svg>
"""
    svg_path.parent.mkdir(parents=True, exist_ok=True)
    svg_path.write_text(svg, encoding="utf-8")

    start_tag = "<!-- DASHBOARD-SUMMARY:START -->"
    end_tag = "<!-- DASHBOARD-SUMMARY:END -->"
    if readme_path.exists():
        content = readme_path.read_text(encoding="utf-8")
        if start_tag in content and end_tag in content:
            gen_raw = raw.get("generated_at", "")
            try:
                dt = datetime.fromisoformat(gen_raw.replace("Z", "+00:00"))
                updated_str = dt.strftime("%d/%m/%Y %H:%M UTC")
            except ValueError:
                updated_str = gen_raw

            block = (
                f"{start_tag}\n"
                f'<p align="center">\n'
                f'  <img src="assets/dashboard-kpi.svg" alt="Avanzamento ore e consumo budget" width="760">\n'
                f"</p>\n"
                f'<p align="center"><sub>Dati complessivi di progetto · Aggiornato il {updated_str}</sub></p>\n'
                f"{end_tag}"
            )
            pattern = re.compile(rf"{re.escape(start_tag)}.*?{re.escape(end_tag)}", re.DOTALL)
            readme_path.write_text(pattern.sub(lambda _: block, content, count=1), encoding="utf-8")

            
if __name__ == "__main__":
    changed = main()
    svg_path = Path(__file__).resolve().parent.parent / "assets" / "dashboard-kpi.svg"
    if changed or not svg_path.exists():
        generate_readme_gauges()