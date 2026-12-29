"""Describes, checks, applies and undoes the changes an instruction proposes.

The checks run twice: once for the preview and again when the person confirms.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..ai.instructions import valid_chart
from ..engine import formula
from ..errors import AppError, Conflict, Invalid, NotFound
from ..format import format_date, format_value
from ..models import Dashboard, GlossaryTerm, Indicator, Schedule, StandingInstruction, Tile, UserAccount
from . import definitions
from .content import (
    RULES,
    can_edit,
    check_currency,
    check_rule,
    create_board,
    set_rule,
    standing_rules,
    suggested_filters,
)
from .generate import measure, tile, tiles_for_indicators
from .schedules import next_run

ALLOWED, APPROVAL, BLOCKED = "allowed", "needs_approval", "blocked"


class Changes:
    def __init__(self, db: Session, user: UserAccount, permissions: set[str], catalog):
        self.db, self.user, self.permissions, self.catalog = db, user, permissions, catalog
        self.currency = standing_rules(db, user)["currency"]

    # --- Preview ---

    def describe(self, change: dict) -> dict:
        """Adds readable rows and a check result to a change."""
        try:
            rows, check, message = getattr(self, f"_describe_{change['op']}")(change)
        except (AppError, KeyError, ValueError) as error:
            detail = getattr(error, "detail", "This change is incomplete")
            return {**change, "rows": [{"item": change["op"].replace("_", " "), "current": "", "new": ""}], "check": BLOCKED, "message": detail}
        return {**change, "rows": rows, "check": check, "message": message}

    def _permit(self, permission: str, granted: str = ALLOWED, message: str = "") -> tuple[str, str]:
        if permission in self.permissions:
            return granted, message
        return BLOCKED, "Your role does not allow this change"

    def _board(self, change: dict) -> tuple[Dashboard, str, str]:
        board = self.db.get(Dashboard, change["dashboard"])
        if not board:
            raise NotFound()
        check, message = self._permit("dashboards.create", ALLOWED, "Saved as a draft until you publish")
        if check == ALLOWED and not can_edit(self.user, board):
            check, message = BLOCKED, "Only the owner can change this dashboard"
        return board, check, message

    def _limits(self, change: dict) -> tuple[Indicator, dict | None, dict]:
        """Returns the indicator, the current target for this scope and the proposed one."""
        indicator = self.catalog.indicator(change["indicator"])
        scope = (change.get("dimension"), change.get("dimension_value"))
        same = [t for t in indicator.targets if (t.dimension, t.dimension_value) == scope]
        old = definitions.target_out(same[-1]) if same else None
        general = next((definitions.target_out(t) for t in indicator.targets if not t.dimension), None)
        base = old or general or {}
        new = {
            "target": change.get("target", base.get("target")), "critical": change.get("critical", base.get("critical")),
            "dimension": scope[0], "dimension_value": scope[1], "valid_from": change.get("valid_from"), "valid_to": None,
        }  # fmt: skip
        if new["target"] is None or new["critical"] is None:
            missing = "a target" if new["target"] is None else "when it should turn red"
            raise Invalid(f"Also say {missing} for {indicator.name}")
        definitions.validate_targets([new], indicator.direction)
        return indicator, old, new

    def _describe_set_target(self, change: dict):
        indicator, old, new = self._limits(change)

        def show(value):
            return "Not set" if value is None else format_value(value, indicator.unit, self.currency)

        scope = change.get("dimension_value") or "all " + (
            self.catalog.label(indicator.breakdowns[0]).lower() + "s" if indicator.breakdowns else "values"
        )
        since = f", from {format_date(change['valid_from'])}" if change.get("valid_from") else ""
        word = "Over" if indicator.direction == "lower" else "Under"
        rows = []
        if "target" in change:
            rows.append({"item": f"{indicator.name}: target", "current": show(old and old["target"]), "new": f"{show(new['target'])}, {scope}{since}"})
        if "critical" in change:
            rows.append({"item": f"{indicator.name}: critical limit", "current": show(old and old["critical"]), "new": f"{word} {show(new['critical'])}"})
        return rows, *self._permit("indicators.define", APPROVAL, "A Data Steward approves this")

    def _describe_create_indicator(self, change: dict):
        tree = formula.parse(change["formula"])
        for slug in formula.terms(tree):
            self.catalog.term(slug)
        if change["kind"] == "KRI":
            raise Invalid("A KRI needs limits, a risk category and a contact. Create it on the KPIs and KRIs page")
        rows = [{"item": f"New {change['kind']}: {change['name']}", "current": "", "new": formula.to_text(tree, self.catalog.label)}]
        return rows, *self._permit("indicators.define", APPROVAL, "A Data Steward approves this")

    def _describe_draft_term(self, change: dict):
        definitions.slugify(change["name"])
        rows = [{"item": f"New term: {change['name']}", "current": "", "new": change["definition"]}]
        return rows, *self._permit("glossary.suggest", APPROVAL, "Saved as a draft for a Data Steward")

    def _describe_add_tile(self, change: dict):
        board, check, message = self._board(change)
        name, count = self.catalog.indicator(change["indicator"]).name, len(board.tiles)
        rows = [{"item": f"{board.name}: tiles", "current": f"{count} tiles", "new": f"{count + 1} tiles, adds {name}"}]
        return rows, check, message

    def _describe_remove_tile(self, change: dict):
        board, check, message = self._board(change)
        found = self._tile(board, change["tile"])
        count = len(board.tiles)
        return [{"item": f"{board.name}: tiles", "current": f"{count} tiles", "new": f"{count - 1} tiles, removes {found.title}"}], check, message

    def _describe_add_filter(self, change: dict):
        board, check, message = self._board(change)
        current, name = (board.filters or {}).get("terms", []), self.catalog.term(change["term"]).name
        if change["term"] in current:
            raise Invalid(f"{board.name} already has a {name.lower()} filter")
        labels = [self.catalog.label(t) for t in current]
        return [{"item": f"{board.name}: filters", "current": ", ".join(labels) or "None", "new": ", ".join([*labels, name])}], check, message

    def _describe_create_dashboard(self, change: dict):
        names = [self.catalog.indicator(s).name for s in change["indicators"]]
        rows = [{"item": f"New dashboard: {change['name']}", "current": "", "new": "Shows " + ", ".join(names)}]
        return rows, *self._permit("dashboards.create", ALLOWED, "Saved as a private draft")

    def _describe_create_schedule(self, change: dict):
        board = self.db.get(Dashboard, change["dashboard"])
        if not board:
            raise NotFound()
        if not board.published_version:
            raise Invalid(f"Publish {board.name} before scheduling it")
        days = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
        when = {"daily": "Every day", "weekly": f"Every {days[change.get('weekday') or 0]}", "monthly": "Day 1 of each month"}[change["frequency"]]
        rows = [{"item": f"Schedule: {board.name}", "current": "None", "new": f"{when} at {change['at_time']}, {change['format'].upper()}, to you"}]
        return rows, *self._permit("schedules.create")

    def _describe_set_rule(self, change: dict):
        value = check_rule(change["rule"], change["value"])
        shared = change.get("scope") == "organisation" or change["rule"] == "fiscal_year_start_month"
        current = standing_rules(self.db, self.user).get(change["rule"], "Not set")
        who = "everyone" if shared else "you"
        if change["rule"] == "currency":
            check_currency(self.db, self.user, change.get("scope", "personal"), value)
        rows = [{"item": RULES[change["rule"]], "current": str(current), "new": f"{value}, for {who}"}]
        if not shared:
            winner = self.db.scalar(
                select(StandingInstruction).where(StandingInstruction.rule == change["rule"], StandingInstruction.user_id == "")
            )
            if winner:
                return rows, ALLOWED, f"The organisation rule {winner.value} still takes priority"
        note = "Amounts are relabelled, not converted" if change["rule"] == "currency" else ""
        return rows, *(self._permit("platform.manage", ALLOWED, note) if shared else (ALLOWED, ""))

    def _tile(self, board: Dashboard, tile_id: str) -> Tile:
        found = next((t for t in board.tiles if tile_id in (t.id, t.title)), None)
        if not found:
            raise NotFound("This tile no longer exists")
        return found

    # --- Apply. Each method returns what is needed to undo it. ---

    def apply(self, change: dict) -> dict:
        if self.describe(change)["check"] == BLOCKED:
            raise Conflict("One of the changes is no longer allowed. Preview the instruction again.")
        undo = getattr(self, f"_apply_{change['op']}")(change)
        self.db.flush()
        return {"op": change["op"], **undo}

    def _submit(self, kind: str, item) -> dict:
        definitions.submit(self.db, kind, item, self.user)
        return {"kind": kind, "id": item.id, "key": item.key, "version": item.version}

    def _apply_set_target(self, change: dict) -> dict:
        indicator, old, new = self._limits(change)
        targets = [definitions.target_out(t) for t in indicator.targets]
        if old:
            targets.remove(old)
            if new["valid_from"] and not old["valid_from"] and not old["valid_to"]:
                targets.append(old)  # the undated target stays in force until the new one starts
        targets.append(new)
        values = {n: getattr(indicator, n) for n in definitions.INDICATOR_FIELDS}
        return self._submit("indicator", definitions.save_indicator(self.db, values, targets, indicator.key))

    def _apply_create_indicator(self, change: dict) -> dict:
        slugs = formula.terms(formula.parse(change["formula"]))
        domain = self.catalog.term(slugs[0]).domain
        values = {
            "kind": change["kind"], "name": change["name"], "formula": change["formula"], "unit": change["unit"],
            "direction": change["direction"], "grain": "month", "owner_id": self.user.id, "domain": domain,
            "description": "Created from an instruction", "breakdowns": [],
        }  # fmt: skip
        return self._submit("indicator", definitions.save_indicator(self.db, values, []))

    def _apply_draft_term(self, change: dict) -> dict:
        values = {
            "name": change["name"], "kind": "measure", "definition": change["definition"],
            "domain": change.get("domain") or "General", "owner_id": self.user.id, "aggregation": "sum",
        }  # fmt: skip
        term = definitions.save_term(self.db, values, None)
        return {"kind": "term", "id": term.id, "key": term.key, "version": term.version}

    def _apply_add_tile(self, change: dict) -> dict:
        board = self.db.get(Dashboard, change["dashboard"])
        indicator, chart = self.catalog.indicator(change["indicator"]), valid_chart(change.get("chart"))
        by = next((b for b in indicator.breakdowns or [] if b in self.catalog.terms), None)
        dims = [] if chart == "card" else [indicator.grain] if chart in ("line", "area") or not by else [by]
        if chart in ("stacked_bar", "heatmap", "pivot") and by:
            dims = [indicator.grain, by] if chart == "stacked_bar" else [by, indicator.grain]
        title = indicator.name if not dims else f"{indicator.name} by {self.catalog.label(dims[0]).lower()}"
        values = tile(title, chart, [measure(indicator.slug, self.catalog)], dims, w=3 if chart == "card" else 6, h=2 if chart == "card" else 4)
        row = Tile(**values, x=0, y=max((t.y + t.h for t in board.tiles), default=0))
        board.tiles.append(row)
        self.db.flush()
        return {"dashboard": board.id, "tile": row.id, "row_version": row.row_version}

    def _apply_remove_tile(self, change: dict) -> dict:
        board = self.db.get(Dashboard, change["dashboard"])
        found = self._tile(board, change["tile"])
        saved = {n: getattr(found, n) for n in ("title", "chart", "plan", "options", "x", "y", "w", "h")}
        board.tiles.remove(found)
        return {"dashboard": board.id, "saved": saved}

    def _apply_add_filter(self, change: dict) -> dict:
        board = self.db.get(Dashboard, change["dashboard"])
        before = dict(board.filters or {})
        board.filters = {**before, "terms": [*before.get("terms", []), change["term"]]}
        return {"dashboard": board.id, "before": before, "after": board.filters}

    def _apply_create_dashboard(self, change: dict) -> dict:
        tiles = tiles_for_indicators(change["indicators"], self.catalog, standing_rules(self.db, self.user)["trend_chart"])
        board = create_board(self.db, self.user, change["name"], tiles, origin="instruction", filters=suggested_filters(tiles, self.catalog))
        return {"dashboard": board.id, "row_version": board.row_version}

    def _apply_create_schedule(self, change: dict) -> dict:
        from .settings import get_setting

        board = self.db.get(Dashboard, change["dashboard"])
        row = Schedule(
            owner_id=self.user.id, name=board.name, object_type="dashboard", object_id=board.id,
            frequency=change["frequency"], at_time=change["at_time"], weekday=change.get("weekday") or 0,
            day_of_month=1, timezone=get_setting(self.db, "timezone"), format=change["format"], recipient_ids=[self.user.id],
        )  # fmt: skip
        row.next_run_at = next_run(row)
        self.db.add(row)
        self.db.flush()
        return {"schedule": row.id}

    def _apply_set_rule(self, change: dict) -> dict:
        scope = "organisation" if change["rule"] == "fiscal_year_start_month" else change.get("scope", "personal")
        old = set_rule(self.db, self.user, scope, change["rule"], change["value"])
        return {"rule": change["rule"], "scope": scope, "before": old, "after": check_rule(change["rule"], change["value"])}

    # --- Undo ---

    def undo(self, entry: dict) -> str:
        """Restores the earlier state, or raises Conflict when someone changed it since."""
        return getattr(self, f"_undo_{entry['op']}")(entry)

    def _undo_definition(self, entry: dict) -> str:
        model = definitions.MODELS[entry["kind"]]
        item = self.db.get(model, entry["id"])
        if not item:
            return "Already removed"
        newer = self.db.scalar(select(model).where(model.key == item.key, model.version > item.version))
        if newer:
            raise Conflict(f"{item.name} was changed again in version {newer.version}, so it was not undone")
        if item.state == "in_review":
            definitions.withdraw(self.db, entry["kind"], item, self.user)
        if item.state == "draft":
            self.db.delete(item)
            return f"Removed the proposed version of {item.name}"
        if item.state == "approved" and item.version > 1:
            earlier = definitions.restore(self.db, entry["kind"], item.key, item.version - 1)
            definitions.submit(self.db, entry["kind"], earlier, self.user)
            return f"{item.name} goes back to version {item.version - 1} after approval"
        raise Conflict(f"{item.name} is approved and may be in use. Ask a Data Steward to retire it.")

    _undo_set_target = _undo_create_indicator = _undo_draft_term = _undo_definition

    def _live_board(self, entry: dict) -> Dashboard:
        board = self.db.get(Dashboard, entry["dashboard"])
        if not board:
            raise Conflict("The dashboard was deleted")
        if not can_edit(self.user, board):
            raise Conflict("The dashboard belongs to someone else now")
        return board

    def _undo_add_tile(self, entry: dict) -> str:
        board = self._live_board(entry)
        found = next((t for t in board.tiles if t.id == entry["tile"]), None)
        if not found:
            return "The tile was already removed"
        if found.row_version != entry["row_version"]:
            raise Conflict(f"{found.title} was edited later, so it was not removed")
        board.tiles.remove(found)
        return f"Removed {found.title} from {board.name}"

    def _undo_remove_tile(self, entry: dict) -> str:
        board = self._live_board(entry)
        board.tiles.append(Tile(**entry["saved"]))
        return f"Put {entry['saved']['title']} back on {board.name}"

    def _undo_add_filter(self, entry: dict) -> str:
        board = self._live_board(entry)
        if board.filters != entry["after"]:
            raise Conflict(f"The filters on {board.name} were changed later, so they were not restored")
        board.filters = entry["before"]
        return f"Restored the filters on {board.name}"

    def _undo_create_dashboard(self, entry: dict) -> str:
        board = self.db.get(Dashboard, entry["dashboard"])
        if not board:
            return "The dashboard was already deleted"
        if board.row_version != entry["row_version"] or board.published_version:
            raise Conflict(f"{board.name} was edited or published later, so it was not deleted")
        self.db.delete(board)
        return f"Deleted {board.name}"

    def _undo_create_schedule(self, entry: dict) -> str:
        row = self.db.get(Schedule, entry["schedule"])
        if row:
            self.db.delete(row)
        return "Removed the schedule"

    def _undo_set_rule(self, entry: dict) -> str:
        owner = "" if entry["scope"] == "organisation" else self.user.id
        if entry["rule"] == "fiscal_year_start_month":
            if str(standing_fiscal(self.db)) != entry["after"]:
                raise Conflict("The fiscal calendar was changed later, so it was not restored")
            set_rule(self.db, self.user, entry["scope"], entry["rule"], entry["before"])
            return "Restored the fiscal calendar"
        row = self.db.scalar(select(StandingInstruction).where(StandingInstruction.rule == entry["rule"], StandingInstruction.user_id == owner))
        if not row or row.value != entry["after"]:
            raise Conflict(f"{RULES[entry['rule']]} was changed later, so it was not restored")
        if entry["before"] is None:
            self.db.delete(row)
        else:
            row.value = entry["before"]
        return f"Restored: {RULES[entry['rule']].lower()}"


def standing_fiscal(db: Session) -> int:
    from .settings import get_setting

    return get_setting(db, "fiscal_year_start_month")


__all__ = ["ALLOWED", "APPROVAL", "BLOCKED", "Changes", "GlossaryTerm"]
