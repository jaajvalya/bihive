import { useEffect, useState } from "react";

import { api } from "../lib/api";
import { when } from "../lib/format";
import { useLoad, usePeople, useReload } from "../lib/hooks";
import type { Board } from "../lib/types";
import { Check, Dialog, Field, Loaded, MultiPick, Problem, useTask, useToast } from "../ui/ui";

interface Shares {
  items: { subject_type: string; subject_id: string; name: string }[];
  groups: { id: string; name: string }[];
}

export function ShareDialog({ board, onClose }: { board: Board; onClose: () => void }) {
  const shares = useLoad<Shares>(["shares", board.id], `/dashboards/${board.id}/shares`);
  const people = usePeople();
  const [everyone, setEveryone] = useState(false);
  const [users, setUsers] = useState<string[]>([]);
  const [groups, setGroups] = useState<string[]>([]);
  const { busy, problem, run } = useTask();
  const reload = useReload();
  const toast = useToast();
  useEffect(() => {
    if (!shares.data) return;
    const of = (type: string) => shares.data.items.filter((s) => s.subject_type === type).map((s) => s.subject_id);
    setEveryone(of("everyone").length > 0);
    setUsers(of("user"));
    setGroups(of("group"));
  }, [shares.data]);
  const save = () => run(async () => {
    const list = [...(everyone ? [{ subject_type: "everyone" }] : []), ...users.map((id) => ({ subject_type: "user", subject_id: id })), ...groups.map((id) => ({ subject_type: "group", subject_id: id }))];
    await api.put(`/dashboards/${board.id}/shares`, { shares: list });
    await reload("shares");
    toast("Sharing is saved");
    onClose();
  });
  return (
    <Dialog title={`Share ${board.name}`} onClose={onClose} foot={<button type="button" className="btn main-action" disabled={busy || !shares.data} onClick={save}>Save sharing</button>}>
      <Loaded request={shares}>
        {(data) => <>
          <Check checked={everyone} onChange={setEveryone}>Everyone in BIHive can open this dashboard</Check>
          <div className="cols two">
            <Field label="People"><MultiPick value={users} onChange={setUsers} all="Nobody chosen" options={(people.data?.items ?? []).map((p) => ({ value: p.id, label: p.name }))} /></Field>
            <Field label="Groups"><MultiPick value={groups} onChange={setGroups} all="No group chosen" options={data.groups.map((g) => ({ value: g.id, label: g.name }))} /></Field>
          </div>
          <p className="muted">Sharing never widens data access. Each person still sees only the rows and columns they are allowed to see.</p>
        </>}
      </Loaded>
      {problem && <Problem text={problem} />}
    </Dialog>
  );
}

interface VersionRow { version: number; created_at: string; by: string; tiles: number; current: boolean }

export function VersionsDialog({ board, onClose }: { board: Board; onClose: () => void }) {
  const versions = useLoad<{ items: VersionRow[] }>(["board-versions", board.id], `/dashboards/${board.id}/versions`);
  const { busy, problem, run } = useTask();
  const reload = useReload();
  const toast = useToast();
  const back = (version: number) => run(async () => {
    await api.post(`/dashboards/${board.id}/rollback/${version}`);
    await reload("dashboard", "board-versions");
    toast(`Version ${version} is shown again`);
    onClose();
  });
  return (
    <Dialog title="Version history" onClose={onClose}>
      <Loaded request={versions}>
        {(data) => (
          <table className="data">
            <thead><tr><th>Version</th><th>Published</th><th>By</th><th className="num">Tiles</th><th /></tr></thead>
            <tbody>{data.items.map((v) => (
              <tr key={v.version}>
                <th scope="row">{v.version}</th><td>{when(v.created_at)}</td><td>{v.by}</td><td className="num">{v.tiles}</td>
                <td>{v.current ? <span className="badge good">Shown now</span> : <button type="button" className="link" disabled={busy} onClick={() => back(v.version)}>Show this version</button>}</td>
              </tr>
            ))}</tbody>
          </table>
        )}
      </Loaded>
      {problem && <Problem text={problem} />}
    </Dialog>
  );
}
