"""Glossary, KPIs and KRIs: drafts, approval, versions, import and duplicate checks."""

import io
import json

import pytest
from openpyxl import load_workbook

TERM = {"name": "Changeover hours", "kind": "measure", "definition": "Hours spent changing products.", "domain": "Production", "aggregation": "sum", "unit": "hours"}
KPI = {
    "kind": "KPI", "name": "Availability", "formula": "{run_hours} / {planned_hours}", "unit": "percent", "direction": "higher",
    "breakdowns": ["plant"], "targets": [{"target": 0.85, "critical": 0.8}],
}  # fmt: skip


def field_id(person, dataset, path):
    found = next(d for d in person.get("/datasets")["items"] if d["label"] == dataset)
    return next(f["id"] for f in person.get(f"/datasets/{found['id']}")["fields"] if f["path"] == path)


def approve(person, title):
    row = next(a for a in person.get("/approvals")["items"] if a["title"].startswith(title))
    return person.post(f"/approvals/{row['id']}/decision", {"approve": True})


def test_term_from_draft_to_new_version(author, steward, second_steward):
    mapping = [{"field_id": field_id(author, "Daily output", "planned_hours"), "preferred": True}]
    created = author.post("/terms", {**TERM, "mappings": mapping}, 201)
    assert created["state"] == "draft"
    query = {"plan": {"measures": [{"term": "changeover_hours"}]}}
    author.post("/queries", query, 422)
    author.post(f"/terms/{created['key']}/submit")
    approval = next(a for a in author.get("/approvals")["items"] if a["title"].startswith("Changeover"))
    author.post(f"/approvals/{approval['id']}/decision", {"approve": True}, 403)
    assert approve(steward, "Changeover hours") == {"status": "approved"}
    assert author.post("/queries", query)["rows"]

    # A steward edits it: version 2 is a draft and version 1 stays in use until another steward approves.
    current = steward.get(f"/terms/{created['key']}")
    edited = steward.put(f"/terms/{created['key']}", {**TERM, "definition": "Planned hours used to change products.", "owner_id": current["owner_id"]}, version=current["row_version"])
    assert (edited["version"], edited["state"]) == (2, "draft")
    assert edited["mappings"][0]["preferred"]
    steward.post(f"/terms/{created['key']}/submit")
    own = next(a for a in steward.get("/approvals")["items"] if a["title"].startswith("Changeover"))
    assert own["own"] and not own["can_decide"]
    assert [c["field"] for c in own["changes"]] == ["definition"]
    steward.post(f"/approvals/{own['id']}/decision", {"approve": True}, 403)
    approve(second_steward, "Changeover hours")
    history = author.get(f"/terms/{created['key']}")["versions"]
    assert [(v["version"], v["state"]) for v in history] == [(2, "approved"), (1, "retired")]
    restored = steward.post(f"/terms/{created['key']}/restore/1")
    assert (restored["version"], restored["definition"]) == (3, TERM["definition"])


def test_rejection_needs_a_reason_and_returns_the_draft(author, steward):
    created = author.post("/terms", {**TERM, "name": "Idle hours"}, 201)
    author.post(f"/terms/{created['key']}/submit")
    row = next(a for a in steward.get("/approvals")["items"] if a["title"].startswith("Idle"))
    steward.post(f"/approvals/{row['id']}/decision", {"approve": False}, 422)
    steward.post(f"/approvals/{row['id']}/decision", {"approve": False, "note": "Say which hours count"})
    assert author.get(f"/terms/{created['key']}")["state"] == "draft"
    assert author.get("/notifications")["items"][0]["body"] == "Say which hours count"


def test_duplicates_are_shown(author):
    created = author.post("/terms", {**TERM, "name": "Stoppage", "synonyms": ["downtime"]}, 201)
    assert created["duplicates"] == ["Downtime hours"]
    author.post("/terms", {**TERM, "name": "Good units"}, 409)


def test_versions_protect_against_lost_changes(author):
    created = author.post("/terms", {**TERM, "name": "Setup hours"}, 201)
    author.put(f"/terms/{created['key']}", {**TERM, "name": "Setup hours"}, 412, version=99)
    author.put(f"/terms/{created['key']}", {**TERM, "name": "Setup hours"}, 422)


def test_repeated_create_with_the_same_key_makes_one_item(author):
    headers = {"Idempotency-Key": "abc-1"}
    first = author.call("POST", "/terms", {**TERM, "name": "Warmup hours"}, status=201, headers=headers)
    second = author.call("POST", "/terms", {**TERM, "name": "Warmup hours"}, status=201, headers=headers)
    assert first.json()["key"] == second.json()["key"]
    assert second.headers["Idempotent-Replay"] == "true"


def test_import_shows_errors_by_row_and_saves_the_rest(steward):
    header = "Name,Type,Definition,Domain,Owner email,Synonyms,Examples,Aggregation,Unit\n"
    good = "Energy use,measure,Energy used on site.,Sustainability,priya.nair@example.com,power; electricity,,sum,number\n"
    rows = header + good + "No owner,measure,Text,Quality,nobody@example.com,,,sum,number\nGood units,measure,Text,Quality,priya.nair@example.com,,,sum,number\n"
    files = {"file": ("terms.csv", rows.encode(), "text/csv")}
    checked = steward.call("POST", "/terms/import", status=200, files=files).json()
    assert [bool(r["errors"]) for r in checked["rows"]] == [False, True, True]
    assert checked["created"] == 0
    saved = steward.call("POST", "/terms/import?save=true", status=200, files=files).json()
    assert saved["created"] == 1
    assert steward.get("/terms?q=electricity")["items"][0]["name"] == "Energy use"


def test_export_can_be_read_back(steward):
    content = steward.call("GET", "/terms/export?format=xlsx", status=200).content
    sheet = load_workbook(io.BytesIO(content)).active
    assert sheet["A1"].value == "Name"
    assert sheet.max_row > 30


def test_glossary_templates_are_offered_as_csv_excel_and_json(steward):
    for path, marker in (("/terms/export", "Name"), ("/datasets/export", "Dataset")):
        csv_text = steward.call("GET", f"{path}?format=csv&template=true", status=200).content.decode("utf-8-sig")
        assert csv_text.splitlines()[0].startswith(marker) or marker in csv_text.splitlines()[0]
        book = load_workbook(io.BytesIO(steward.call("GET", f"{path}?format=xlsx&template=true", status=200).content))
        assert marker in [cell.value for cell in book.active[1]]
        payload = json.loads(steward.call("GET", f"{path}?format=json&template=true", status=200).content)
        assert payload and marker in payload[0]


def test_admin_can_import_business_terms_and_a_viewer_cannot(admin, viewer):
    viewer.call("POST", "/terms/import", status=403, files={"file": ("terms.json", b"[]", "application/json")})
    rows = [{"Name": "Admin upload hours", "Type": "measure", "Definition": "Hours uploaded by an administrator.", "Domain": "Production",
             "Owner email": "sam.okafor@example.com", "Synonyms": "", "Examples": "", "Aggregation": "sum", "Unit": "hours"}]  # fmt: skip
    files = {"file": ("terms.json", json.dumps(rows).encode(), "application/json")}
    assert admin.call("POST", "/terms/import?save=true", status=200, files=files).json()["created"] == 1
    assert admin.get("/terms?q=Admin%20upload")["items"][0]["name"] == "Admin upload hours"


def test_json_terms_can_be_imported(steward):
    rows = [{"Name": "Oven hours", "Type": "measure", "Definition": "Hours the oven ran.", "Domain": "Production",
             "Owner email": "priya.nair@example.com", "Synonyms": ["bake hours"], "Examples": "", "Aggregation": "sum", "Unit": "hours"}]  # fmt: skip
    files = {"file": ("terms.json", json.dumps(rows).encode(), "application/json")}
    saved = steward.call("POST", "/terms/import?save=true", status=200, files=files).json()
    assert saved["created"] == 1
    assert steward.get("/terms?q=bake")["items"][0]["name"] == "Oven hours"


def test_technical_glossary_upload_updates_a_field(steward, viewer, admin):
    viewer.call("POST", "/datasets/import", status=403, files={"file": ("technical.json", b"[]", "application/json")})
    row = json.loads(steward.call("GET", "/datasets/export?format=json&template=true", status=200).content)[0]
    row["Description"] = "Uploaded from the technical glossary"
    files = {"file": ("technical.json", json.dumps([row]).encode(), "application/json")}
    checked = steward.call("POST", "/datasets/import", status=200, files=files).json()
    assert checked["rows"][0]["errors"] == []
    assert steward.call("POST", "/datasets/import?save=true", status=200, files=files).json()["created"] == 1
    dataset = next(item for item in steward.get("/datasets")["items"] if item["path"] == row["Dataset"])
    field = next(item for item in steward.get(f"/datasets/{dataset['id']}")["fields"] if item["path"] == row["Field"])
    assert field["description"] == "Uploaded from the technical glossary"
    row["Description"] = field["description"]
    previous = field["sensitivity"]
    row["Sensitivity"] = "restricted" if previous != "restricted" else "internal"
    admin_files = {"file": ("technical.json", json.dumps([row]).encode(), "application/json")}
    assert admin.call("POST", "/datasets/import?save=true", status=200, files=admin_files).json()["created"] == 1
    updated = next(item for item in admin.get(f"/datasets/{dataset['id']}")["fields"] if item["path"] == row["Field"])
    assert updated["sensitivity"] == row["Sensitivity"]
    row["Sensitivity"] = previous
    admin.call("POST", "/datasets/import?save=true", status=200, files={"file": ("technical.json", json.dumps([row]).encode(), "application/json")})


def test_formula_cells_in_exports_are_text(author):
    author.post("/terms", {**TERM, "name": "Bad name", "definition": "=HYPERLINK(1)"}, 201)
    text = author.call("GET", "/terms/export?format=csv", status=200).content.decode("utf-8-sig")
    assert "'=HYPERLINK(1)" in text


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"formula": "{rework_units} / {units_started}"}, "not an approved term"),
        ({"formula": "{plant} / {units_started}"}, "breakdown"),
        ({"targets": [{"target": 0.8, "critical": 0.85}]}, "at or below"),
        ({"targets": [{"target": 0.85, "critical": 0.8}, {"target": 0.9, "critical": 0.8}]}, "same period"),
        ({"kind": "KRI"}, "risk category"),
        ({"direction": "sideways"}, "higher or lower"),
    ],
)
def test_indicator_checks(author, change, message):
    assert message in author.post("/indicators", {**KPI, **change}, 422)["detail"]


def test_indicator_preview_then_approval(author, steward, db):
    preview = author.post("/indicators/preview", {"indicator": KPI, "known_value": 0.5})
    assert len(preview["rows"]) == 12
    assert preview["check"]["matches"] is False
    again = author.post("/indicators/preview", {"indicator": KPI, "known_value": round(preview["latest"], 4)})
    assert again["check"]["matches"] is True
    assert "Availability" not in [i["name"] for i in author.get("/indicators")["items"]]

    created = author.post("/indicators", KPI, 201)
    author.post(f"/indicators/{created['key']}/submit")
    approve(steward, "Availability")
    result = author.post("/queries", {"plan": {"measures": [{"indicator": "availability"}]}, "chart": "card"})
    assert result["card"]["status"] in ("on_target", "watch", "critical")


def test_target_for_one_plant_beats_the_general_one(author, steward):
    item = next(i for i in author.get("/indicators")["items"] if i["slug"] == "first_pass_yield")
    body = {k: item[k] for k in ("kind", "name", "description", "domain", "formula", "unit", "direction", "grain", "breakdowns", "owner_id")}
    targets = [{"target": 0.97, "critical": 0.96}, {"target": 0.9, "critical": 0.85, "dimension": "plant", "dimension_value": "Plant B"}]
    author.put(f"/indicators/{item['key']}", {**body, "targets": targets}, version=item["row_version"])
    author.post(f"/indicators/{item['key']}/submit")
    approve(steward, "First pass yield")
    plan = {"measures": [{"indicator": "first_pass_yield"}], "period": {"last": 12, "unit": "month"}}
    one = author.post("/queries", {"plan": {**plan, "filters": [{"term": "plant", "op": "in", "value": ["Plant B"]}]}, "chart": "card"})
    assert (one["card"]["target"], one["card"]["status"]) == (0.9, "on_target")
    assert author.post("/queries", {"plan": plan, "chart": "card"})["card"]["target"] == 0.97


def test_terms_in_use_cannot_be_retired(steward):
    term = next(t for t in steward.get("/terms?q=scrapped")["items"] if t["slug"] == "scrapped_units")
    answer = steward.call("DELETE", f"/terms/{term['key']}", status=422).json()
    assert "Scrap rate" in answer["detail"]


def test_suggested_terms_are_drafts_with_a_source(steward):
    dataset = next(d for d in steward.get("/datasets")["items"] if d["label"] == "Warranty claims")
    made = steward.post("/terms/suggestions", {"dataset_id": dataset["id"], "domain": "Quality"}, 201)["items"]
    assert made
    assert all(t["state"] == "draft" and t["source"] != "manual" for t in made)
    assert not any("email" in t["name"].lower() for t in made)
