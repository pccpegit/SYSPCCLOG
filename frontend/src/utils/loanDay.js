// SYSPCC-051 — the daily report («Hoy»): pure, from loans that bring their `returns[]`.
import { plainQty } from './toolLoans';

// Quantities have 3 decimals: add them as integers.
const toMilli = (value) => Math.round(Number(value) * 1000);

/**
 * `{ lent, returned, totals }` of `day`. `lent`: loans with that `loan_date`. `returned`:
 * `[{ loan, event }]` for the returns of that day. `totals`: one entry per unit with `out`,
 * `back` and `pending` (what left that day and has not come back).
 */
export function summarizeDay(loans, day) {
  const lent = loans.filter((loan) => loan.loan_date === day);
  const returned = loans.flatMap((loan) => (loan.returns ?? [])
    .filter((event) => event.returned_on === day)
    .map((event) => ({ loan, event })));
  const byUnit = new Map();
  const add = (unit, field, value) => {
    const entry = byUnit.get(unit) ?? { unit, out: 0, back: 0, pending: 0 };
    entry[field] += toMilli(value);
    byUnit.set(unit, entry);
  };
  lent.forEach((loan) => {
    add(loan.inventory.unit, 'out', loan.quantity);
    add(loan.inventory.unit, 'pending', loan.pending_quantity);
  });
  returned.forEach(({ loan, event }) => add(loan.inventory.unit, 'back', event.quantity));
  const totals = [...byUnit.values()].map((t) => ({
    unit: t.unit, out: t.out / 1000, back: t.back / 1000, pending: t.pending / 1000,
  }));
  return { lent, returned, totals };
}

const groupKey = (loan) => `${loan.worker.key}|${loan.kind}`;

/** How much of a loan came back in good state (never more than what was lent). */
const goodQuantity = (loan) => Math.min(
  toMilli(loan.quantity),
  (loan.returns ?? []).filter((r) => r.condition === 'OK').reduce((sum, r) => sum + toMilli(r.quantity), 0),
);

const isNewer = (a, b) => a.loan_date > b.loan_date || (a.loan_date === b.loan_date && a.id > b.id);

/**
 * «Volver a prestar»: for each worker and kind, one form preset from `loans` (the ones of a day,
 * with their `returns[]`). Per item only the most recent loan counts: it is proposed with what came
 * back in good state, if that loan is already returned. Damaged and lost are never proposed.
 * Returns `Map(key -> { preset, count, items: Set(inventory id) })`, without empty groups.
 */
export function relendGroups(loans) {
  const latest = new Map();
  loans.filter((loan) => loan.status !== 'cancelled').forEach((loan) => {
    const key = groupKey(loan);
    const items = latest.get(key) ?? new Map();
    const previous = items.get(loan.inventory.id);
    if (!previous || isNewer(loan, previous)) items.set(loan.inventory.id, loan);
    latest.set(key, items);
  });
  const groups = new Map();
  latest.forEach((items, key) => {
    const good = [...items.values()]
      .filter((loan) => loan.status === 'closed')
      .map((loan) => ({ loan, milli: goodQuantity(loan) }))
      .filter(({ milli }) => milli > 0);
    if (good.length === 0) return;
    const { worker, kind } = good[0].loan;
    groups.set(key, {
      count: good.length,
      items: new Set(good.map(({ loan }) => loan.inventory.id)),
      preset: {
        worker: worker.personal_id != null
          ? { kind: 'personal', id: worker.personal_id, name: worker.name }
          : { kind: 'manual', name: worker.name },
        position: worker.position ?? '',
        kind,
        lines: good.map(({ loan, milli }) => ({ inventory: String(loan.inventory.id), quantity: plainQty(milli / 1000) })),
      },
    });
  });
  return groups;
}

/** The preset offered on the row of `loan`: only if its item is part of it. */
export function relendFor(groups, loan) {
  const group = groups.get(groupKey(loan));
  return group?.items.has(loan.inventory.id) ? group : undefined;
}
