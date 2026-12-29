import type { Status } from "../lib/types";

const STATUS: Record<Status, [string, string, string]> = {
  on_target: ["✓", "On target", "good"],
  watch: ["!", "Watch", "watch"],
  critical: ["✕", "Critical", "bad"],
  none: ["", "No target", "plain"],
};

export function StatusBadge({ status }: { status: Status }) {
  const [icon, word, tone] = STATUS[status] ?? STATUS.none;
  return <span className={`badge ${tone}`}>{icon && <span aria-hidden="true">{icon}</span>} {word}</span>;
}

const STATES: Record<string, [string, string]> = {
  draft: ["Draft", "plain"], in_review: ["In review", "watch"], approved: ["Approved", "good"], retired: ["Retired", "plain"],
  queued: ["Queued", "plain"], running: ["Running", "blue"], ready: ["Ready", "good"], failed: ["Failed", "bad"], cancelled: ["Cancelled", "plain"], expired: ["Expired", "plain"],
  active: ["Active", "good"], failing: ["Not responding", "bad"], new: ["New", "plain"],
  allowed: ["Allowed", "good"], needs_approval: ["Needs approval", "watch"], blocked: ["Blocked", "bad"],
  passed: ["Passed", "good"], warning: ["Warning", "watch"], skipped: ["Not checked", "plain"],
  success: ["Success", "good"], denied: ["Denied", "bad"], failure: ["Failed", "bad"], error: ["Error", "bad"], info: ["Info", "plain"],
  applied: ["Applied", "good"], undone: ["Undone", "plain"], done: ["Done", "good"], dead: ["Failed", "bad"],
};
const ICONS: Record<string, string> = { good: "✓", watch: "!", bad: "✕" };

export function StateBadge({ state }: { state: string }) {
  const [word, tone] = STATES[state] ?? [state.replaceAll("_", " "), "plain"];
  return <span className={`badge ${tone}`}>{ICONS[tone] && <span aria-hidden="true">{ICONS[tone]}</span>} {word}</span>;
}
