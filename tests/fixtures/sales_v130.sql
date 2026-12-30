INSERT INTO products (id, barcode, name_en, price, cost, stock_qty, is_weighted,
    is_composite, is_service, price_change_allowed, is_age_restricted, reorder_point,
    preferred_qty, is_active, version_id, last_modified)
    VALUES (12, '0012', 'Tea', 125, 80, 8, 0, 0, 0, 0, 0, 1, 10, 1, 1, CURRENT_TIMESTAMP);
INSERT INTO customers (id, name, is_company, credit_limit, current_debt, payment_terms,
    loyalty_points, is_active, last_modified)
    VALUES (21, 'Test', 0, 500, 75, 10, 12, 1, CURRENT_TIMESTAMP);
INSERT INTO documents (id, document_number, type, date, user_id, status, synced)
    VALUES (30, 'S-30', 'sale', CURRENT_TIMESTAMP, 7, 'COMPLETED', 0);
INSERT INTO sales VALUES (30, 21, 250, 0, 0, 250, 'NONE', 0, 'CASH', NULL);
INSERT INTO sale_items VALUES (33, 30, 12, 2, 125, 125, 'NONE', 0, 0, 250, NULL);
INSERT INTO sale_payments VALUES (34, 30, 'CASH', 250);
