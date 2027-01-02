import { useEffect, useState } from 'react';
import { findInventoryBySerial } from '../api/almacen';

const DELAY_MS = 400;

/**
 * Other items already carrying this serial (SYSPCC-051): `{ item, more }` or null. Serials are not
 * unique, so it only informs. It waits for a pause in typing, ignores superseded answers and stays
 * silent when the lookup fails.
 */
export default function useSerialDuplicate(serial, ownId) {
  const key = String(serial ?? '').trim();
  const [found, setFound] = useState({ key: '', item: null, more: 0 });

  useEffect(() => {
    if (!key) return undefined;
    let alive = true;
    const timer = setTimeout(async () => {
      try {
        const { data } = await findInventoryBySerial(key);
        const rows = data?.results ?? data ?? [];
        const others = rows.filter((row) => row.id !== ownId);
        const total = (data?.count ?? rows.length) - (rows.length - others.length);
        if (alive) setFound({ key, item: others[0] ?? null, more: Math.max(total - 1, 0) });
      } catch {
        if (alive) setFound({ key, item: null, more: 0 });
      }
    }, DELAY_MS);
    return () => { alive = false; clearTimeout(timer); };
  }, [key, ownId]);

  return found.key === key && found.item ? found : null;
}
