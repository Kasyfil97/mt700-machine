import type { FindingStatus } from "./api";
import { STATUS_LABEL } from "./api";

export function StatusBadge({ status }: { status: string }) {
  const label = (STATUS_LABEL as Record<string, string>)[status] ?? status;
  return <span className={`badge badge-${status.toLowerCase()}`}>{label}</span>;
}

export function Counts({ counts }: { counts: Partial<Record<FindingStatus, number>> }) {
  const order: FindingStatus[] = ["DISCREPANT", "NEEDS_REVIEW", "NOT_CHECKED", "COMPLIANT"];
  const shown = order.filter((s) => counts[s]);
  if (!shown.length) return <span className="muted">—</span>;
  return (
    <span className="counts">
      {shown.map((s) => (
        <span key={s} className={`count count-${s.toLowerCase()}`} title={STATUS_LABEL[s]}>
          {counts[s]}
        </span>
      ))}
    </span>
  );
}

export function fmtDate(value: string | null | undefined) {
  if (!value) return "—";
  return new Date(value).toLocaleString("id-ID", { dateStyle: "medium", timeStyle: "short" });
}

export function show(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "string") return value;
  return JSON.stringify(value, null, 1);
}
