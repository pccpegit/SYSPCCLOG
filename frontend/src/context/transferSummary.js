import { createContext, useContext } from 'react';

// SYSPCC-047 — contadores de traslados del almacén activo (insignia del menú).
export const TransferSummaryContext = createContext({ summary: null, refresh: () => {} });

export const useTransferSummary = () => useContext(TransferSummaryContext);
