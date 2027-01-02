import { createContext, useContext } from 'react';

// SYSPCC-051 — loan counters of the active warehouse (menu badge and «Vigentes» cards).
export const LoanSummaryContext = createContext({ summary: null, status: 'loading', refresh: () => {} });

export const useLoanSummary = () => useContext(LoanSummaryContext);
