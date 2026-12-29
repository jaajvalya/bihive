export type Status = "on_target" | "watch" | "critical" | "none";

export interface Column {
  key: string;
  label: string;
  role: "time" | "dimension" | "measure";
  type: string;
  grain?: string | null;
  unit?: string;
  additive?: boolean;
  indicator?: string;
  indicator_kind?: string;
  version?: number;
  direction?: "higher" | "lower";
}

export type Row = Record<string, string | number | null>;

export interface Definition {
  type: string;
  slug: string;
  name: string;
  version: number;
  definition: string;
  formula: string;
  terms: { name: string; definition?: string; source: string }[];
}

export interface Limits {
  target: number;
  critical: number;
}

export interface Card {
  value: number | null;
  previous?: number | null;
  status: Status;
  target?: number | null;
  critical?: number | null;
  distance?: number | null;
  basis: string;
}

export interface Result {
  columns: Column[];
  rows: Row[];
  card?: Card;
  target?: Limits | null;
  meta: {
    source: string;
    dataset: string;
    dataset_id: string;
    dataset_path: string;
    sensitivity: string;
    as_of: string | null;
    period: { start: string; end: string } | null;
    definitions: Definition[];
    excluded_filters: { term: string; label: string }[];
    truncated: boolean;
    row_limit: number;
    query: { language: string; text: string };
    row_rules: string[];
    cached: boolean;
    stale: boolean;
    late?: boolean;
  };
}

export interface Period {
  last?: number;
  unit?: string;
  start?: string;
  end?: string;
}

export interface Filter {
  term: string;
  op?: string;
  value: unknown;
  optional?: boolean;
}

export interface Plan {
  measures: { indicator?: string; term?: string; version?: number }[];
  dimensions: string[];
  filters?: Filter[];
  period?: Period | null;
  sort?: { by: string; dir: "asc" | "desc" }[];
  limit?: number;
}

export interface TileData {
  id?: string;
  title: string;
  chart: string;
  plan: Plan | null;
  options: Record<string, unknown>;
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface BoardSummary {
  id: string;
  name: string;
  description: string;
  domain: string;
  owner: string;
  own: boolean;
  published_version: number | null;
  favourite: boolean;
  updated_at: string;
  last_refresh_at: string | null;
  origin: string;
}

export interface BoardFilters {
  terms: string[];
  defaults: Record<string, string[]>;
  period: Period | null;
}

export interface Board extends BoardSummary {
  filters: BoardFilters;
  tiles: TileData[];
  is_draft: boolean;
  can_edit: boolean;
  row_version: number;
  refresh_every_hours: number | null;
  unpublished_changes: boolean;
  views: { id: string; name: string; state: { period?: Period; terms?: Record<string, string[]> } }[];
}

export interface Me {
  id: string;
  name: string;
  email: string;
  job_title: string;
  roles: string[];
  permissions: string[];
  csrf_token: string;
  preview: { by: string } | null;
  unread: number;
  can_export: boolean;
  rules: { currency: string; trend_chart: string };
  settings: { timezone: string; fiscal_year_start_month: number; logo_text: string; session_idle_minutes: number; ai_enabled: boolean };
  sample_data: boolean;
  ai_model: string;
}

export interface Catalog {
  indicators: { slug: string; name: string; kind: string; unit: string; grain: string; breakdowns: string[]; datasets: string[] }[];
  measures: { slug: string; name: string; unit: string; datasets: string[] }[];
  dimensions: { slug: string; name: string; parent: string | null; datasets: string[] }[];
  datasets: { id: string; label: string; has_time: boolean }[];
}

export interface Target extends Limits {
  dimension: string | null;
  dimension_value: string | null;
  valid_from: string | null;
  valid_to: string | null;
}

export interface Indicator {
  id: string;
  key: string;
  slug: string;
  version: number;
  state: string;
  kind: "KPI" | "KRI";
  name: string;
  description: string;
  domain: string;
  formula: string;
  formula_text: string;
  unit: string;
  direction: "higher" | "lower";
  grain: string;
  breakdowns: string[];
  owner_id: string | null;
  owner?: string;
  risk_category: string;
  risk_appetite: string;
  escalation_contact_id: string | null;
  linked_kpis: string[];
  targets: Target[];
  row_version: number;
  created_by: string | null;
  updated_at: string;
  pending_version?: number | null;
  pending_state?: string | null;
  status?: Status;
  value?: number | null;
  period?: string | null;
}

export interface Version {
  id: string;
  version: number;
  state: string;
  changes: { field: string; old: unknown; new: unknown }[];
  author: string;
  created_at: string;
  approver: string;
  approved_at: string | null;
}

export interface UsedBy {
  indicators: { key: string; name: string; kind: string; state: string }[];
  dashboards: { id: string; name: string; published: boolean }[];
  reports: { id: string; name: string }[];
}

export interface Mapping {
  field_id: string;
  preferred: boolean;
  field?: string;
  field_label?: string;
  dataset?: string;
  dataset_label?: string;
  dataset_id?: string;
  removed?: boolean;
}

export interface Term {
  id: string;
  key: string;
  slug: string;
  version: number;
  state: string;
  name: string;
  kind: "measure" | "dimension";
  definition: string;
  domain: string;
  owner_id: string | null;
  synonyms: string[];
  examples: string;
  aggregation: string | null;
  unit: string;
  parent_slug: string | null;
  source: string;
  confidence: number | null;
  row_version: number;
  created_by: string | null;
  mappings: Mapping[];
  duplicates?: string[];
}

export interface Dataset {
  id: string;
  path: string;
  label: string;
  kind: string;
  description: string;
  sensitivity: string;
  time_field_path: string | null;
  export_allowed: boolean;
  expected_refresh_hours: number;
  last_refresh_at: string | null;
  profile: { row_count: number; sampled: boolean; grain: string | null; warnings: string[] } | null;
  profiled_at: string | null;
  row_version: number;
  connection: string;
  connection_id: string;
  field_count: number;
  fields?: DatasetField[];
  joins?: { id: string; left_dataset_id: string; right_dataset_id: string; keys: [string, string][]; cardinality: string }[];
}

export interface DatasetField {
  id: string;
  path: string;
  label: string;
  data_type: string;
  source_type: string;
  description: string;
  unit: string;
  valid_values: string[];
  sensitivity: string;
  removed: boolean;
  manual: string[];
  row_version: number;
  profile: { null_rate: number; distinct: number; min: string | null; max: string | null } | null;
}

export interface Summary {
  sentences: string[];
  facts: string[];
  engine: string;
  note?: string;
}

export interface Report {
  id: string;
  title: string;
  text: string;
  form: { measures: string[]; breakdowns: string[]; period: Period; compare: boolean; filters: Filter[]; chart: string };
  status: "queued" | "running" | "ready" | "failed" | "cancelled";
  message: string;
  saved: boolean;
  created_at: string;
  finished_at: string | null;
  content?: { tiles: TileData[]; summary: Summary } | null;
}

export interface Person {
  id: string;
  name: string;
  job_title: string;
}
