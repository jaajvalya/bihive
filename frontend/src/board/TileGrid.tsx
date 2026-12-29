// A fixed set of tiles, used by reports and recommendations.
import { useCatalog, useMe } from "../lib/hooks";
import type { TileData } from "../lib/types";
import { Tile, type PageState, type Shown } from "./Tile";

const NOTHING: PageState = { period: null, terms: {} };

export function TileGrid({ tiles, onExport }: { tiles: TileData[]; onExport?: (shown: Shown) => void }) {
  const me = useMe();
  const catalog = useCatalog();
  return (
    <div className="board">
      {tiles.map((tile, i) => (
        <div key={tile.id ?? i} style={{ gridColumn: `${tile.x + 1} / span ${tile.w}`, gridRow: `${tile.y + 1} / span ${tile.h}`, display: "grid", minWidth: 0 }}>
          <Tile tile={tile} page={NOTHING} catalog={catalog.data} currency={me.rules.currency} onExport={me.can_export ? onExport : undefined} />
        </div>
      ))}
    </div>
  );
}
