import { getToolLoans } from '../../../api/almacen';

/** Largest page the server accepts. */
const PAGE = 100;

/**
 * Walks the pages of `tool-loans/` up to `max` loans. Returns `{ rows, total }`; when
 * `rows.length < total` the caller must say that what it shows is partial.
 */
export default async function fetchAllLoans(params, warehouseId, max) {
  const rows = [];
  let total = 0;
  for (let page = 1; rows.length < max; page += 1) {
    const { data } = await getToolLoans({ ...params, page, page_size: PAGE }, warehouseId);
    const results = data?.results ?? [];
    total = data?.count ?? results.length;
    rows.push(...results);
    if (!data?.next && (results.length === 0 || rows.length >= total)) break;
  }
  return { rows: rows.slice(0, max), total: Math.max(total, rows.length) };
}
