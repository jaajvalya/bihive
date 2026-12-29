import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useContext } from "react";

import { api } from "./api";
import type { Catalog, Me, Person } from "./types";

export const MeContext = createContext<Me | null>(null);

/** The signed-in person. Only used below the shell, where it is always set. */
export function useMe(): Me {
  return useContext(MeContext)!;
}

export function useCan() {
  const me = useMe();
  return (permission: string) => me.permissions.includes(permission);
}

export function useLoad<T>(key: unknown[], path: string, options: { enabled?: boolean; every?: number; stale?: number } = {}) {
  return useQuery<T>({
    queryKey: key,
    queryFn: ({ signal }) => api.get<T>(path, { signal, background: options.every !== undefined }),
    enabled: options.enabled, refetchInterval: options.every, staleTime: options.stale,
  });
}

export const useCatalog = () => useLoad<Catalog>(["catalog"], "/catalog", { stale: 60_000 });
export const usePeople = () => useLoad<{ items: Person[] }>(["people"], "/people", { stale: 300_000 });

/** Reloads lists after a change. Keys are the first part of the query keys that changed. */
export function useReload() {
  const client = useQueryClient();
  return (...keys: string[]) => Promise.all(keys.map((key) => client.invalidateQueries({ queryKey: [key] })));
}
