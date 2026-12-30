import client from './client';

/** GET /suppliers/ */
export const getSuppliers = (params) =>
  client.get('/suppliers/', { params });

/**
 * Every supplier, page by page. `/suppliers/` pages by 20 and takes no
 * `page_size`, and a selector needs the whole list (SYSPCC-050).
 */
export const getAllSuppliers = async (params = {}) => {
  const all = [];
  for (let page = 1; page <= 50; page += 1) {
    const { data } = await client.get('/suppliers/', { params: { ...params, page } });
    if (!Array.isArray(data?.results)) return Array.isArray(data) ? data : all;
    all.push(...data.results);
    if (!data.next) break;
  }
  return all;
};

/** POST /suppliers/ */
export const createSupplier = (data) =>
  client.post('/suppliers/', data);

/** GET /quotations/?request={requestId} */
export const getQuotations = (requestId) =>
  client.get('/quotations/', { params: { request: requestId } });

/** POST /quotations/ */
export const createQuotation = (data) =>
  client.post('/quotations/', data);

/** POST /quotations/{id}/select/ */
export const selectQuotation = (id) =>
  client.post(`/quotations/${id}/select/`);

/** GET /purchase-orders/ */
export const getPurchaseOrders = (params) =>
  client.get('/purchase-orders/', { params });

/** POST /purchase-orders/ */
export const createPurchaseOrder = (data) =>
  client.post('/purchase-orders/', data);
