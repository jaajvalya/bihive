import { fileSize, when } from "../lib/format";
import { useLoad } from "../lib/hooks";
import { StateBadge } from "../ui/status";
import { Empty, Loaded, PageHead } from "../ui/ui";

interface ExportRow {
  id: string;
  title: string;
  format: string;
  status: string;
  message: string;
  file_name: string;
  size_bytes: number;
  truncated: boolean;
  created_at: string;
  expires_at: string | null;
}

export function Downloads() {
  const list = useLoad<{ items: ExportRow[] }>(["exports"], "/exports", { every: 4000 });
  const waiting = list.data?.items.some((e) => e.status === "queued" || e.status === "running");
  return (
    <>
      <PageHead title="Downloads" sub={waiting ? "A file is being made. This page updates by itself." : "Files are kept for 7 days"} />
      <Loaded request={list} height={240}>
        {({ items }) => items.length ? (
          <div className="card scroll" style={{ padding: 0 }}>
            <table className="data">
              <thead><tr><th>File</th><th>Format</th><th>Made</th><th className="num">Size</th><th>State</th><th /></tr></thead>
              <tbody>{items.map((e) => {
                const expired = e.expires_at !== null && new Date(e.expires_at) < new Date();
                return (
                  <tr key={e.id}>
                    <th scope="row">{e.title}{e.truncated && <><br /><span className="muted small">Some rows were left out because of the row limit</span></>}{e.message && e.status === "failed" && <><br /><span className="muted small">{e.message}</span></>}</th>
                    <td>{e.format.toUpperCase()}</td>
                    <td>{when(e.created_at)}</td>
                    <td className="num">{e.size_bytes ? fileSize(e.size_bytes) : ""}</td>
                    <td><StateBadge state={expired ? "expired" : e.status} /></td>
                    <td>{e.status === "ready" && !expired && <a className="btn small" href={`/api/v1/exports/${e.id}/file`}>Download</a>}</td>
                  </tr>
                );
              })}</tbody>
            </table>
          </div>
        ) : <Empty title="No files yet">Export a dashboard or a report and the file appears here.</Empty>}
      </Loaded>
    </>
  );
}
