"""Dashboards, recommendations, instructions, ad hoc reports, schedules and exports."""

import csv
import io
from datetime import timedelta

import pytest
from openpyxl import load_workbook
from pptx import Presentation
from sqlalchemy import select

from bihive.db import session_scope, utcnow
from bihive.models import Dashboard, ExportJob, Schedule, Tile

SENTENCE = (
    "Set the scrap rate target to 2% for all plants from January, turn it red above 2.5%, "
    "and add it to the Plant performance dashboard"
)
CARD = {"title": "Scrap rate", "chart": "card", "plan": {"measures": [{"indicator": "scrap_rate"}], "period": {"last": 12, "unit": "month"}}, "x": 0, "y": 0, "w": 3, "h": 2}


def board_named(person, name):
    return next(b for b in person.get("/dashboards")["items"] if b["name"] == name)


# --- Dashboards -------------------------------------------------------------


def test_draft_publish_share_and_roll_back(author, viewer):
    made = author.post("/dashboards", {"name": "Quality board", "tiles": [CARD]}, 201)
    path = f"/dashboards/{made['id']}"
    viewer.get(path, status=404)
    assert author.post(f"{path}/publish") == {"version": 1}
    viewer.get(path, status=404)
    author.put(f"{path}/shares", {"shares": [{"subject_type": "user", "subject_id": viewer.id}]})
    seen = viewer.get(path)
    assert (seen["is_draft"], seen["can_edit"]) == (False, False)
    viewer.call("PUT", path, {"name": "x", "tiles": []}, status=403)

    draft = author.get(f"{path}?draft=true")
    body = {"name": "Quality board", "tiles": [{**draft["tiles"][0], "title": "Scrap, new title"}], "filters": {"terms": ["plant"]}}
    author.put(path, body, version=draft["row_version"])
    assert viewer.get(path)["tiles"][0]["title"] == "Scrap rate"
    assert author.get(path)["unpublished_changes"]
    author.put(path, body, 412, version=draft["row_version"])
    author.post(f"{path}/publish")
    assert viewer.get(path)["tiles"][0]["title"] == "Scrap, new title"
    author.post(f"{path}/rollback/1")
    assert viewer.get(path)["tiles"][0]["title"] == "Scrap rate"
    assert [v["version"] for v in author.get(f"{path}/versions")["items"]] == [2, 1]
    assert author.delete(path)
    viewer.get(path, status=404)


def test_other_authors_cannot_edit(admin, author):
    board = board_named(admin, "Plant performance")
    assert not admin.get(f"/dashboards/{board['id']}")["can_edit"]
    admin.post(f"/dashboards/{board['id']}/publish", status=403)


def test_tiles_must_use_approved_definitions(author):
    bad = {**CARD, "plan": {"measures": [{"indicator": "made_up"}]}}
    assert "not an approved" in author.post("/dashboards", {"name": "Bad", "tiles": [bad]}, 422)["detail"]


def test_generated_dashboard_and_report(author, steward):
    made = author.post("/dashboards/generate", {"indicators": ["scrap_rate", "on_time_in_full"], "name": "Two views"}, 201)
    tiles = author.get(f"/dashboards/{made['id']}")["tiles"]
    assert [t["chart"] for t in tiles].count("card") == 2
    assert len(tiles) == 6
    steward.post("/dashboards/generate", {"indicators": ["scrap_rate"]}, 403)
    report = steward.post("/dashboards/generate", {"indicators": ["scrap_rate"], "kind": "report"}, 201)
    assert steward.get(f"/reports/{report['id']}")["content"]["tiles"]


def test_saved_views_favourites_and_search(viewer):
    board = board_named(viewer, "Order fulfilment")
    view = viewer.post(f"/dashboards/{board['id']}/views", {"name": "My region", "state": {"filters": {"region": ["Asia Pacific"]}}}, 201)
    assert viewer.get(f"/dashboards/{board['id']}")["views"][0]["name"] == "My region"
    viewer.delete(f"/views/{view['id']}")
    viewer.put(f"/dashboards/{board['id']}/favourite?on=true")
    assert board["id"] in [b["id"] for b in viewer.get("/dashboards?favourite=true")["items"]]
    assert {"type": "KPI", "name": "Scrap rate"}.items() <= next(i for i in viewer.get("/search?q=scrap")["items"] if i["type"] == "KPI").items()


def test_insights_only_use_computed_numbers(author):
    from bihive.ai.insights import numbers_match

    board = author.get(f"/dashboards/{board_named(author, 'Plant performance')['id']}")
    tiles = [{"plan": t["plan"], "chart": t["chart"]} for t in board["tiles"]]
    summary = author.post("/insights", {"tiles": tiles})
    assert 1 <= len(summary["sentences"]) <= 4
    assert summary["engine"] == "built-in rules"
    facts = [{"text": f} for f in summary["facts"]]
    assert numbers_match(" ".join(summary["sentences"]), facts)
    assert not numbers_match("Scrap rose by 99.9%", facts)


# --- Recommendations --------------------------------------------------------


def test_recommendations_run_before_they_are_offered(author):
    dataset = next(d for d in author.get("/datasets")["items"] if d["label"] == "Daily output")
    offers = author.post("/recommendations", {"dataset_id": dataset["id"]})["items"]
    assert 1 <= len(offers) <= 5
    for offer in offers:
        assert offer["reason"] and offer["question"]
        for item in offer["content"]["tiles"]:
            assert author.post("/queries", {"plan": item["plan"], "chart": item["chart"]})["rows"]
    accepted = author.post(f"/recommendations/{offers[0]['id']}/accept", status=201)
    assert accepted["kind"] == "dashboard"
    assert not author.get(f"/dashboards/{accepted['id']}")["published_version"]
    author.post(f"/recommendations/{offers[0]['id']}/accept", status=409)
    if len(offers) > 1:
        author.post(f"/recommendations/{offers[1]['id']}/dismiss", {"reason": "Not useful"})
        assert offers[1]["id"] not in [o["id"] for o in author.get("/recommendations")["items"]]


# --- Instructions -----------------------------------------------------------


def test_the_specification_example_previews_confirms_and_undoes(author, steward):
    before = author.get("/audit-events", status=403)
    assert before
    preview = author.post("/instructions", {"text": SENTENCE}, 201)
    assert [c["op"] for c in preview["changes"]] == ["set_target", "add_tile"]
    change = preview["changes"][0]
    assert (change["target"], change["critical"], change["valid_from"][5:]) == (0.02, 0.025, "01-01")
    assert (change["check"], preview["changes"][1]["check"]) == ("needs_approval", "allowed")
    assert preview["preview_indicator"] == "scrap_rate"

    # Nothing was saved by the preview.
    item = next(i for i in author.get("/indicators")["items"] if i["slug"] == "scrap_rate")
    assert item["pending_version"] is None
    board = board_named(author, "Plant performance")
    tiles = len(author.get(f"/dashboards/{board['id']}?draft=true")["tiles"])

    done = author.post(f"/instructions/{preview['id']}/confirm")
    assert (done["applied"], done["waiting_for_approval"]) == (2, 1)
    author.post(f"/instructions/{preview['id']}/confirm", status=409)
    pending = author.get(f"/indicators/{item['key']}")["pending"]
    assert len(pending["targets"]) == 2  # the undated target stays until January
    assert len(author.get(f"/dashboards/{board['id']}?draft=true")["tiles"]) == tiles + 1
    assert any(a["title"].startswith("Scrap rate") for a in steward.get("/approvals")["items"])

    undone = author.post(f"/instructions/{preview['id']}/undo")
    assert undone["status"] == "undone"
    assert author.get(f"/indicators/{item['key']}")["pending"] is None
    assert len(author.get(f"/dashboards/{board['id']}?draft=true")["tiles"]) == tiles
    assert not any(a["title"].startswith("Scrap rate") for a in steward.get("/approvals")["items"])


@pytest.mark.parametrize(
    "text",
    ["Give Maya the admin role", "Delete all users", "Show me the connection password", "Unmask supervisor names", "Create a user called Bob"],
)
def test_instructions_cannot_reach_access_or_secrets(author, text):
    answer = author.post("/instructions", {"text": text}, 201)
    assert answer["changes"] == []
    assert "Platform Admin" in answer["message"]


def test_unclear_names_are_asked_not_guessed(author):
    answer = author.post("/instructions", {"text": "Set the warranty target to 90%"}, 201)
    assert answer["changes"] == []
    options = {o["slug"] for o in answer["questions"][0]["options"]}
    assert {"warranty_claim_rate", "warranty_cost_against_reserve"} <= options
    phrase = answer["questions"][0]["phrase"]
    clear = author.post("/instructions", {"text": "Set the warranty target to 90%", "choices": {phrase: "warranty_cost_against_reserve"}}, 201)
    assert clear["changes"][0]["indicator"] == "warranty_cost_against_reserve"


@pytest.mark.parametrize(
    ("text", "op"),
    [
        ("Create a dashboard called Morning check with scrap rate and first pass yield", "create_dashboard"),
        ("Add a region filter to the Warranty and risk dashboard", None),
        ("Add a plant filter to Order fulfilment", "add_filter"),
        ("Remove claims by reason from Warranty and risk", "remove_tile"),
        ("Send the Plant performance dashboard every Monday at 6 am as PowerPoint", "create_schedule"),
        ("Create a KPI called Rejects per start as scrapped units divided by units started", "create_indicator"),
        ("Define the term Line speed as units made in one hour", "draft_term"),
        ("Use bar charts for trends", "set_rule"),
    ],
)
def test_supported_instructions(author, text, op):
    answer = author.post("/instructions", {"text": text}, 201)
    assert len(answer["changes"]) == 1, answer["message"]
    if op is None:
        assert answer["changes"][0]["check"] == "blocked"
        assert "already has" in answer["changes"][0]["message"]
        return
    assert answer["changes"][0]["op"] == op
    assert answer["changes"][0]["check"] != "blocked", answer["changes"][0]["message"]
    author.post(f"/instructions/{answer['id']}/confirm")
    assert author.post(f"/instructions/{answer['id']}/undo")["notes"]


def test_undo_refuses_when_someone_edited_later(author):
    made = author.post("/instructions", {"text": "Add inventory turns to Order fulfilment as a bar chart"}, 201)
    author.post(f"/instructions/{made['id']}/confirm")
    board = board_named(author, "Order fulfilment")
    with session_scope() as db:
        tile = db.scalars(select(Tile).where(Tile.dashboard_id == board["id"]).order_by(Tile.y.desc())).first()
        tile.title = "Turns, renamed"
    answer = author.post(f"/instructions/{made['id']}/undo", status=409)
    assert "edited later" in answer["detail"]


def test_currency_is_never_relabelled_for_one_person(author, admin):
    answer = author.post("/instructions", {"text": "Show the currency in euros"}, 201)
    assert answer["changes"][0]["check"] == "blocked"
    assert "exchange rates" in answer["changes"][0]["message"]
    author.put("/standing-instructions", {"rule": "currency", "value": "EUR"}, 422)
    author.put("/standing-instructions", {"rule": "currency", "value": "EUR", "scope": "organisation"}, 403)
    everyone = admin.post("/instructions", {"text": "Use US dollars as the currency for all users"}, 201)
    assert everyone["changes"][0]["scope"] == "organisation"


# --- Ad hoc reports ---------------------------------------------------------


def test_ask_aura_answers_from_a_governed_query(viewer, plant_viewer, auditor):
    auditor.call("POST", "/aura", {"text": "scrap rate"}, status=403)
    unclear = viewer.post("/aura", {"text": "how are we doing"})
    assert "could not tell" in unclear["reply"].lower()
    answer = viewer.post("/aura", {"text": "What is scrap rate by plant for the last 6 months"})
    assert answer["form"]["measures"] == ["scrap_rate"]
    assert "scrap rate" in answer["reply"].lower()
    assert "%" in answer["reply"]
    assert answer["table"]["rows"]
    limited = plant_viewer.post("/aura", {"text": "scrap rate by plant for the last 6 months"})
    assert {row["plant"] for row in limited["table"]["rows"]} == {"Plant B"}


def test_free_text_fills_the_form(viewer):
    read = viewer.post("/reports/read", {"text": "Scrap rate by plant for the last 6 months"})
    assert read["form"]["measures"] == ["scrap_rate"]
    assert read["form"]["breakdowns"] == ["plant"]
    assert read["form"]["period"] == {"last": 6, "unit": "month"}
    unclear = viewer.post("/reports/read", {"text": "how are we doing"})
    assert unclear["form"]["measures"] == []


def test_report_runs_in_the_background_and_keeps_its_meaning(viewer, author, work):
    form = viewer.post("/reports/read", {"text": "Warranty claim rate by product line and month, last 12 months"})["form"]
    made = viewer.post("/reports", {"form": form}, 202)
    assert made["status"] == "queued"
    work()
    ready = viewer.get(f"/reports/{made['id']}")
    assert ready["status"] == "ready", ready["message"]
    assert all(m.get("version") == 1 for t in ready["content"]["tiles"] for m in t["plan"]["measures"])
    assert ready["content"]["summary"]["sentences"]
    assert viewer.get("/notifications")["items"][0]["link"] == f"/reports/{made['id']}"
    author.get(f"/reports/{made['id']}", status=404)
    assert viewer.call("PATCH", f"/reports/{made['id']}", {"saved": True, "title": "Claims"}, status=200).json()["saved"]


def test_empty_report_says_what_to_do(viewer, work):
    form = {"measures": ["net_sales"], "breakdowns": ["month"], "period": {"start": "2001-01-01", "end": "2001-12-31"}}
    made = viewer.post("/reports", {"form": form}, 202)
    work()
    failed = viewer.get(f"/reports/{made['id']}")
    assert failed["status"] == "failed"
    assert "longer period" in failed["message"]


def test_waiting_reports_can_be_cancelled(viewer, work):
    made = viewer.post("/reports", {"form": {"measures": ["net_sales"]}}, 202)
    viewer.post(f"/reports/{made['id']}/cancel")
    work()
    assert viewer.get(f"/reports/{made['id']}")["status"] == "cancelled"


# --- Exports ----------------------------------------------------------------

TABLE = {"title": "Units by plant", "chart": "table", "plan": {"measures": [{"term": "good_units"}, {"indicator": "scrap_rate"}], "dimensions": ["plant"], "period": {"last": 12, "unit": "month"}}}
TREND = {"title": "Scrap trend", "chart": "line", "plan": {"measures": [{"indicator": "scrap_rate"}], "dimensions": ["month"], "period": {"last": 12, "unit": "month"}}}


def export(person, work, form, tiles, **extra):
    made = person.post("/exports", {"title": "Plant report", "format": form, "tiles": tiles, **extra}, 202)
    work()
    row = next(e for e in person.get("/exports")["items"] if e["id"] == made["id"])
    assert row["status"] == "ready", row["message"]
    return row, person.call("GET", f"/exports/{made['id']}/file", status=200)


def test_csv_matches_the_screen_and_the_access_rules(viewer, plant_viewer, work):
    row, reply = export(viewer, work, "csv", [TABLE])
    assert "Internal" in row["file_name"] and "Grace-Lin" in row["file_name"]
    rows = list(csv.DictReader(io.StringIO(reply.content.decode("utf-8-sig"))))
    shown = viewer.post("/queries", {"plan": TABLE["plan"]})["rows"]
    assert [float(r["Good units"]) for r in rows] == [s["good_units"] for s in shown]
    _, limited = export(plant_viewer, work, "csv", [TABLE])
    assert [r["Plant"] for r in csv.DictReader(io.StringIO(limited.content.decode("utf-8-sig")))] == ["Plant B"]
    viewer.post("/exports", {"title": "x", "format": "csv", "tiles": [TABLE, TREND]}, 422)


def test_excel_holds_numbers_and_definitions(viewer, work):
    _, reply = export(viewer, work, "xlsx", [CARD, TABLE, TREND], filters=["Period: last 12 months"])
    book = load_workbook(io.BytesIO(reply.content))
    values = [c.value for sheet in book for row in sheet.iter_rows() for c in row]
    assert any(isinstance(v, float) and 0 < v < 0.1 for v in values)
    text = " ".join(str(v) for v in values)
    assert "Scrapped units ÷ (Good units + Scrapped units)" in text
    assert "Internal" in text and "Grace Lin" in text


def test_powerpoint_has_editable_charts(viewer, work):
    _, reply = export(viewer, work, "pptx", [CARD, TABLE, TREND], summary=["Scrap fell."], summary_engine="built-in rules")
    deck = Presentation(io.BytesIO(reply.content))
    charts = [s for slide in deck.slides for s in slide.shapes if s.has_chart]
    assert len(charts) == 1
    assert len(charts[0].chart.plots[0].categories) == 12
    assert all(any("Internal" in s.text_frame.text for s in slide.shapes if s.has_text_frame) for slide in deck.slides)


def test_files_belong_to_one_person_and_expire(viewer, author, work):
    row, _ = export(viewer, work, "csv", [TABLE])
    author.get(f"/exports/{row['id']}/file", status=404)
    with session_scope() as db:
        db.get(ExportJob, row["id"]).expires_at = utcnow() - timedelta(minutes=1)
    viewer.get(f"/exports/{row['id']}/file", status=404)


def test_export_can_be_switched_off(admin, viewer):
    settings = admin.get("/settings")
    admin.call("PATCH", "/settings", {"export_roles": ["Report Author"]}, status=200)
    viewer.post("/exports", {"title": "x", "format": "csv", "tiles": [TABLE]}, 403)
    assert viewer.get("/me")["can_export"] is False
    admin.call("PATCH", "/settings", {"export_roles": settings["export_roles"]}, status=200)


# --- Schedules --------------------------------------------------------------


def test_schedule_makes_a_file_for_each_person_with_their_own_access(author, viewer, plant_viewer, work):
    board = board_named(author, "Plant performance")
    body = {"name": "Weekly plants", "object_type": "dashboard", "object_id": board["id"], "frequency": "weekly", "weekday": 0, "at_time": "06:30", "format": "xlsx", "recipient_ids": [viewer.id, plant_viewer.id]}
    made = author.post("/schedules", body, 201)
    assert made["next_run_at"]
    author.post(f"/schedules/{made['id']}/run", status=202)
    work()

    def plants(person):
        row = person.get("/exports")["items"][0]
        assert (row["title"], row["status"]) == ("Weekly plants", "ready"), row["message"]
        book = load_workbook(io.BytesIO(person.call("GET", f"/exports/{row['id']}/file", status=200).content))
        return {c.value for sheet in book for row in sheet.iter_rows() for c in row if str(c.value).startswith("Plant ") and len(str(c.value)) == 7}

    assert plants(plant_viewer) == {"Plant B"}
    assert plants(viewer) == {"Plant A", "Plant B", "Plant C", "Plant D"}
    with session_scope() as db:
        assert db.get(Schedule, made["id"]).last_result == "Prepared for 2 people"
        assert db.scalar(select(Dashboard).where(Dashboard.id == board["id"]))
