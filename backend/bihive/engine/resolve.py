"""Turns a plan that names terms into fields, joins and access rules on one dataset."""

from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..errors import NoDataAccess, PlanError
from ..models import Connection, Dataset, DatasetJoin, Field, GlossaryTerm, Indicator
from . import formula
from .plan import GRAINS, Measure, QueryPlan, period_bounds
from .policy import EffectivePolicy


class Catalog:
    """Approved meaning and selected data. Everything else is invisible to queries."""

    def __init__(self, db: Session, draft_indicators: list[Indicator] = ()):
        self.terms = {
            t.slug: t for t in db.scalars(select(GlossaryTerm).where(GlossaryTerm.state == "approved"))
        }
        self.datasets = {
            d.id: d
            for d in db.scalars(
                select(Dataset).where(Dataset.selected.is_(True)).options(selectinload(Dataset.fields))
            )
        }
        self.fields = {f.id: (f, d) for d in self.datasets.values() for f in d.fields}
        self.connections = {c.id: c for c in db.scalars(select(Connection))}
        self.joins: dict[str, list[DatasetJoin]] = {}
        for join in db.scalars(select(DatasetJoin)):
            self.joins.setdefault(join.left_dataset_id, []).append(join)
        self.indicators: dict[str, Indicator] = {}
        self.versions: dict[tuple[str, int], Indicator] = {}
        for item in db.scalars(select(Indicator).where(Indicator.state.in_(("approved", "retired")))):
            self.versions[(item.slug, item.version)] = item
            if item.state == "approved":
                self.indicators[item.slug] = item
        for draft in draft_indicators:
            self.indicators[draft.slug] = draft
            self.versions[(draft.slug, draft.version)] = draft

    def term(self, slug: str) -> GlossaryTerm:
        if slug not in self.terms:
            raise PlanError(f"“{slug.replace('_', ' ')}” is not an approved term", term=slug)
        return self.terms[slug]

    def indicator(self, slug: str, version: int | None = None) -> Indicator:
        found = self.versions.get((slug, version)) if version else self.indicators.get(slug)
        if not found:
            raise PlanError(f"“{slug.replace('_', ' ')}” is not an approved KPI or KRI", indicator=slug)
        return found

    def mapped_fields(self, slug: str) -> list[tuple[Field, Dataset]]:
        """Usable fields for a term, preferred first."""
        mappings = sorted(self.term(slug).mappings, key=lambda m: not m.preferred)
        found = [self.fields[m.field_id] for m in mappings if m.field_id in self.fields]
        return [(f, d) for f, d in found if not f.removed]

    def label(self, slug: str) -> str:
        if slug in GRAINS:
            return slug.capitalize()
        if slug in self.indicators:
            return self.indicators[slug].name
        return self.terms[slug].name if slug in self.terms else slug

    def field_for(self, slug: str, base: Dataset, allow_join: bool = True):
        """Finds the field for a term on `base`, or on a dataset joined many-to-one."""
        candidates = self.mapped_fields(slug)
        for item, dataset in candidates:
            if dataset.id == base.id:
                return item, None
        if allow_join:
            for join in self.joins.get(base.id, []):
                for item, dataset in candidates:
                    if dataset.id == join.right_dataset_id and join.cardinality in ("many_to_one", "one_to_one"):
                        return item, join
        return None


@dataclass(frozen=True)
class Ref:
    alias: str
    field: Field


@dataclass
class ResolvedMeasure:
    key: str
    label: str
    tree: formula.Node
    unit: str
    indicator: Indicator | None = None


@dataclass
class ResolvedDimension:
    key: str
    label: str
    ref: Ref
    grain: str | None = None


@dataclass
class ResolvedFilter:
    ref: Ref
    op: str
    values: list
    label: str
    from_policy: bool = False


@dataclass
class ResolvedJoin:
    alias: str
    dataset: Dataset
    keys: list


@dataclass
class Resolved:
    dataset: Dataset
    connection: Connection
    measures: list[ResolvedMeasure] = field(default_factory=list)
    leaves: dict[str, tuple[Ref, str]] = field(default_factory=dict)  # term slug -> (field, aggregation)
    dimensions: list[ResolvedDimension] = field(default_factory=list)
    filters: list[ResolvedFilter] = field(default_factory=list)
    joins: list[ResolvedJoin] = field(default_factory=list)
    time_ref: Ref | None = None
    start: date | None = None
    end: date | None = None
    sort: list[tuple[str, str]] = field(default_factory=list)
    limit: int = 1000
    fiscal_start: int = 1
    excluded: list[dict] = field(default_factory=list)
    definitions: list[dict] = field(default_factory=list)


def coerce(value, item: Field):
    kind = item.data_type
    try:
        if value is None:
            return None
        if kind in ("integer", "number"):
            return float(value) if kind == "number" else int(value)
        if kind in ("date", "datetime"):
            return value if isinstance(value, date) else datetime.fromisoformat(str(value)).date()
        if kind == "boolean":
            return value if isinstance(value, bool) else str(value).lower() in ("true", "1", "yes")
        if isinstance(value, dict | list):
            raise ValueError
        return str(value)
    except (TypeError, ValueError) as error:
        raise PlanError(f"“{value}” is not a valid value for {item.label}") from error


def filter_values(op: str, value, item: Field) -> list:
    values = list(value) if isinstance(value, list | tuple) else [value]
    if op == "between" and len(values) != 2:
        raise PlanError(f"Give a lower and an upper value for {item.label}")
    if op not in ("in", "not_in", "between") and len(values) != 1:
        raise PlanError(f"Give one value for {item.label}")
    if len(values) > 1000:
        raise PlanError("A filter can hold up to 1,000 values")
    return [coerce(v, item) for v in values]


def choose_dataset(plan: QueryPlan, catalog: Catalog, trees: list[formula.Node]) -> Dataset:
    needed = list(dict.fromkeys(slug for tree in trees for slug in formula.terms(tree)))
    dimensions = [d for d in plan.dimensions if d not in GRAINS]
    if plan.dataset:
        match = next((d for d in catalog.datasets.values() if plan.dataset in (d.id, d.path)), None)
        if not match:
            raise PlanError("This dataset is not selected for use in BIHive")
        candidates = [match]
    else:
        source = needed or dimensions
        if not source:
            raise PlanError("Choose at least one measure")
        candidates = []
        for slug in source:
            fields = catalog.mapped_fields(slug)
            if not fields:
                raise PlanError(f"“{catalog.label(slug)}” is not mapped to an available field", term=slug)
            candidates += [d for _, d in fields if d not in candidates]
    usable = [d for d in candidates if all(catalog.field_for(s, d, allow_join=False) for s in needed)]
    if not usable:
        raise PlanError("These measures come from different datasets. Show them on separate charts.")
    for dataset in usable:
        if all(catalog.field_for(s, dataset) for s in dimensions):
            return dataset
    missing = [catalog.label(s) for s in dimensions if not catalog.field_for(s, usable[0])]
    raise PlanError(f"{usable[0].label} cannot be broken down by {', '.join(missing)}", dimensions=missing)


def measure_tree(measure: Measure, catalog: Catalog) -> tuple[formula.Node, Indicator | None]:
    if measure.indicator:
        indicator = catalog.indicator(measure.indicator, measure.version)
        return formula.parse(indicator.formula), indicator
    term = catalog.term(measure.term)
    if term.kind != "measure":
        raise PlanError(f"{term.name} is a breakdown, not a measure")
    return formula.TermRef(measure.term), None


def resolve(
    plan: QueryPlan, catalog: Catalog, policy: EffectivePolicy, *, today: date, fiscal_start: int = 1
) -> Resolved:
    pairs = [(m, *measure_tree(m, catalog)) for m in plan.measures]
    base = choose_dataset(plan, catalog, [tree for _, tree, _ in pairs])
    result = Resolved(
        dataset=base,
        connection=catalog.connections[base.connection_id],
        limit=plan.limit,
        fiscal_start=fiscal_start,
    )

    def locate(slug: str) -> Ref | None:
        found = catalog.field_for(slug, base)
        if not found:
            return None
        item, join = found
        return Ref(_join_alias(result, catalog, join), item) if join else Ref("t0", item)

    def readable(ref: Ref, label: str) -> Ref:
        if ref.field.id in policy.masked:
            raise NoDataAccess(f"{label} is masked for you. Ask the data owner for access.")
        return ref

    by_path = {f.path: f for f in base.fields if not f.removed}
    if base.time_field_path and base.time_field_path in by_path:
        result.time_ref = Ref("t0", by_path[base.time_field_path])

    for measure, tree, indicator in pairs:
        for slug in formula.terms(tree):
            term = catalog.term(slug)
            if term.kind != "measure":
                raise PlanError(f"{term.name} is a breakdown and cannot be used in a formula")
            aggregation = term.aggregation or "sum"
            if aggregation == "avg_over_time" and not result.time_ref:
                raise PlanError(f"{term.name} needs a dataset with a date field")
            result.leaves[slug] = (readable(locate(slug), term.name), aggregation)
        if indicator:
            result.definitions.append(_indicator_definition(indicator, tree, catalog, result))
        else:
            result.definitions.append(_term_definition(catalog.term(measure.term), result))
        unit = indicator.unit if indicator else catalog.term(measure.term).unit
        label = indicator.name if indicator else catalog.label(measure.key)
        result.measures.append(ResolvedMeasure(measure.key, label, tree, unit, indicator))

    for slug in plan.dimensions:
        if slug in GRAINS:
            if not result.time_ref:
                raise PlanError(f"{base.label} has no date field, so it cannot be shown by {slug}")
            result.dimensions.append(ResolvedDimension(slug, slug.capitalize(), result.time_ref, slug))
            continue
        term = catalog.term(slug)
        if term.kind != "dimension":
            raise PlanError(f"{term.name} is a measure, not a breakdown")
        result.dimensions.append(ResolvedDimension(slug, term.name, readable(locate(slug), term.name)))

    for item in plan.filters:
        term = catalog.terms.get(item.term)
        ref = locate(item.term) if term else None
        if ref is None:
            if item.optional:
                result.excluded.append({"term": item.term, "label": catalog.label(item.term)})
                continue
            catalog.term(item.term)
            raise PlanError(f"{base.label} cannot be filtered by {catalog.label(item.term)}")
        readable(ref, term.name)
        result.filters.append(
            ResolvedFilter(ref, item.op, filter_values(item.op, item.value, ref.field), term.name)
        )

    if plan.period:
        if result.time_ref:
            result.start, result.end = period_bounds(plan.period, today, fiscal_start)
        else:
            result.excluded.append({"term": "period", "label": "Period"})

    keys = [m.key for m in result.measures] + [d.key for d in result.dimensions]
    for sort in plan.sort:
        if sort.by not in keys:
            raise PlanError(f"Cannot sort by “{sort.by}” because it is not in the chart")
        result.sort.append((sort.by, sort.dir))
    if not result.sort:
        timed = [d.key for d in result.dimensions if d.grain]
        if timed:
            result.sort = [(timed[0], "asc")]
        elif result.measures and result.dimensions:
            result.sort = [(result.measures[0].key, "desc")]
        elif result.dimensions:
            result.sort = [(result.dimensions[0].key, "asc")]

    _apply_row_rules(result, catalog, policy, locate)
    return result


def _join_alias(result: Resolved, catalog: Catalog, join: DatasetJoin) -> str:
    for existing in result.joins:
        if existing.dataset.id == join.right_dataset_id:
            return existing.alias
    alias = f"t{len(result.joins) + 1}"
    result.joins.append(ResolvedJoin(alias, catalog.datasets[join.right_dataset_id], join.keys))
    return alias


def _apply_row_rules(result: Resolved, catalog: Catalog, policy: EffectivePolicy, locate) -> None:
    """Adds row rules for every dataset in the query. A rule that cannot be applied refuses the query."""
    checked: set[str] = set()
    while True:
        pending = [
            (d, a) for d, a in [(result.dataset, "t0")] + [(j.dataset, j.alias) for j in result.joins]
            if d.id not in checked
        ]
        if not pending:
            return
        for dataset, alias in pending:
            checked.add(dataset.id)
            for rule in policy.rules_for(dataset.id):
                ref = None
                if rule.term in catalog.terms:
                    direct = catalog.field_for(rule.term, dataset, allow_join=False)
                    ref = Ref(alias, direct[0]) if direct else locate(rule.term)
                if ref is None:
                    raise NoDataAccess(
                        f"The access rule “{rule.policy_name}” cannot be applied to {dataset.label}, "
                        "so its data is not shown. Ask your administrator."
                    )
                values = [coerce(v, ref.field) for v in rule.value]
                result.filters.append(ResolvedFilter(ref, rule.op, values, rule.policy_name, from_policy=True))


def _source_name(result: Resolved, ref: Ref) -> str:
    return f"{result.dataset.path}.{ref.field.path}"


def _term_definition(term: GlossaryTerm, result: Resolved) -> dict:
    return {
        "type": "term",
        "slug": term.slug,
        "name": term.name,
        "version": term.version,
        "definition": term.definition,
        "formula": term.name,
        "terms": [{"name": term.name, "source": _source_name(result, result.leaves[term.slug][0])}],
    }


def _indicator_definition(indicator: Indicator, tree, catalog: Catalog, result: Resolved) -> dict:
    return {
        "type": indicator.kind,
        "slug": indicator.slug,
        "name": indicator.name,
        "version": indicator.version,
        "state": indicator.state,
        "definition": indicator.description,
        "formula": formula.to_text(tree, catalog.label),
        "terms": [
            {
                "name": catalog.label(slug),
                "definition": catalog.term(slug).definition,
                "source": _source_name(result, result.leaves[slug][0]),
            }
            for slug in formula.terms(tree)
        ],
    }
