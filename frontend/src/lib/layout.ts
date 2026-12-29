// Tile positions on the 12-column grid. Moving a tile pushes the others down and closes gaps.
import type { TileData } from "./types";

export const COLUMNS = 12;
type Box = Pick<TileData, "id" | "x" | "y" | "w" | "h">;

const hits = (a: Box, b: Box) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

export function settle<T extends Box>(tiles: T[], fixed?: string): T[] {
  const order = [...tiles].sort((a, b) => a.y - b.y || (a.id === fixed ? -1 : b.id === fixed ? 1 : 0) || a.x - b.x);
  const placed: T[] = [];
  for (const tile of order) {
    const next = { ...tile };
    while (placed.some((p) => hits(p, next))) next.y += 1;
    while (next.y > 0 && !placed.some((p) => hits(p, { ...next, y: next.y - 1 }))) next.y -= 1;
    placed.push(next);
  }
  return tiles.map((t) => placed.find((p) => p.id === t.id)!);
}

export function change<T extends Box>(tiles: T[], id: string, box: Partial<Box>): T[] {
  return settle(
    tiles.map((t) => {
      if (t.id !== id) return t;
      const w = Math.min(COLUMNS, Math.max(2, box.w ?? t.w));
      const h = Math.min(12, Math.max(1, box.h ?? t.h));
      return { ...t, w, h, x: Math.min(COLUMNS - w, Math.max(0, box.x ?? t.x)), y: Math.max(0, box.y ?? t.y) };
    }),
    id,
  );
}

export function bottom(tiles: Box[]): number {
  return Math.max(0, ...tiles.map((t) => t.y + t.h));
}
