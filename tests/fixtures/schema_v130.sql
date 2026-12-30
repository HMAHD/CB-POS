CREATE TABLE roles (
	id INTEGER NOT NULL,
	name VARCHAR(50) NOT NULL,
	access_level INTEGER NOT NULL,
	last_modified DATETIME NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (name)
);
CREATE INDEX ix_roles_last_modified ON roles (last_modified);
CREATE TABLE permissions (
	id INTEGER NOT NULL,
	code VARCHAR(50) NOT NULL,
	description VARCHAR(200),
	"group" VARCHAR(50) NOT NULL,
	last_modified DATETIME NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (code)
);
CREATE INDEX ix_permissions_last_modified ON permissions (last_modified);
CREATE TABLE price_lists (
	id INTEGER NOT NULL,
	name VARCHAR(100) NOT NULL,
	is_active BOOLEAN NOT NULL,
	start_date DATETIME,
	end_date DATETIME,
	last_modified DATETIME NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (name)
);
CREATE INDEX ix_price_lists_last_modified ON price_lists (last_modified);
CREATE TABLE void_reasons (
	id INTEGER NOT NULL,
	description VARCHAR(100) NOT NULL,
	code VARCHAR(20) NOT NULL,
	last_modified DATETIME NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (code)
);
CREATE INDEX ix_void_reasons_last_modified ON void_reasons (last_modified);
CREATE TABLE units (
	id INTEGER NOT NULL,
	name VARCHAR(50) NOT NULL,
	abbreviation VARCHAR(10) NOT NULL,
	decimal_places INTEGER NOT NULL,
	is_active BOOLEAN NOT NULL,
	last_modified DATETIME NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (name)
);
CREATE INDEX ix_units_last_modified ON units (last_modified);
CREATE TABLE categories (
	id INTEGER NOT NULL,
	name VARCHAR(100) NOT NULL,
	color VARCHAR(7) NOT NULL,
	parent_id INTEGER,
	tax_exempt BOOLEAN NOT NULL,
	last_modified DATETIME NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (name),
	FOREIGN KEY(parent_id) REFERENCES categories (id)
);
CREATE INDEX ix_categories_last_modified ON categories (last_modified);
CREATE TABLE suppliers (
	id INTEGER NOT NULL,
	company_name VARCHAR(100) NOT NULL,
	contact_person VARCHAR(100),
	phone VARCHAR(20),
	email VARCHAR(100),
	address VARCHAR(200),
	tax_number VARCHAR(50),
	contact_details VARCHAR(200),
	current_payable NUMERIC(12, 2) NOT NULL,
	payment_terms INTEGER NOT NULL,
	is_active BOOLEAN NOT NULL,
	last_modified DATETIME NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (company_name)
);
CREATE INDEX ix_suppliers_last_modified ON suppliers (last_modified);
CREATE UNIQUE INDEX ix_suppliers_phone ON suppliers (phone);
CREATE TABLE payment_methods (
	id INTEGER NOT NULL,
	name VARCHAR(50) NOT NULL,
	is_cash BOOLEAN NOT NULL,
	open_drawer BOOLEAN NOT NULL,
	shortcut VARCHAR(10),
	is_active BOOLEAN NOT NULL,
	last_modified DATETIME NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (name)
);
CREATE INDEX ix_payment_methods_last_modified ON payment_methods (last_modified);
CREATE TABLE sync_logs (
	id INTEGER NOT NULL,
	terminal_id VARCHAR(50) NOT NULL,
	direction VARCHAR(10) NOT NULL,
	sync_type VARCHAR(30) NOT NULL,
	records_count INTEGER NOT NULL,
	status VARCHAR(20) NOT NULL,
	error_message VARCHAR(500),
	started_at DATETIME NOT NULL,
	completed_at DATETIME,
	PRIMARY KEY (id)
);
CREATE INDEX ix_sync_logs_terminal_id ON sync_logs (terminal_id);
CREATE TABLE sync_queue (
	id INTEGER NOT NULL,
	table_name VARCHAR(50) NOT NULL,
	record_id INTEGER NOT NULL,
	action VARCHAR(10) NOT NULL,
	payload TEXT NOT NULL,
	created_at DATETIME NOT NULL,
	sent_at DATETIME,
	status VARCHAR(20) NOT NULL,
	retry_count INTEGER NOT NULL,
	error_message VARCHAR(500),
	PRIMARY KEY (id)
);
CREATE INDEX ix_sync_queue_status ON sync_queue (status);
CREATE INDEX ix_sync_queue_created_at ON sync_queue (created_at);
CREATE INDEX ix_sync_queue_table_name ON sync_queue (table_name);
CREATE TABLE role_permissions (
	role_id INTEGER NOT NULL,
	permission_id INTEGER NOT NULL,
	PRIMARY KEY (role_id, permission_id),
	FOREIGN KEY(role_id) REFERENCES roles (id),
	FOREIGN KEY(permission_id) REFERENCES permissions (id)
);
CREATE TABLE users (
	id INTEGER NOT NULL,
	username VARCHAR(100) NOT NULL,
	pin_hash VARCHAR(256) NOT NULL,
	role_id INTEGER,
	is_active BOOLEAN NOT NULL,
	failed_login_attempts INTEGER DEFAULT '0' NOT NULL,
	locked_until DATETIME,
	last_modified DATETIME NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (username),
	FOREIGN KEY(role_id) REFERENCES roles (id)
);
CREATE INDEX ix_users_last_modified ON users (last_modified);
CREATE TABLE promotions (
	id INTEGER NOT NULL,
	name VARCHAR(100) NOT NULL,
	start_time DATETIME NOT NULL,
	end_time DATETIME NOT NULL,
	days_of_week VARCHAR(50),
	type VARCHAR(20) NOT NULL,
	value NUMERIC(12, 2) NOT NULL,
	is_active BOOLEAN NOT NULL,
	category_id INTEGER,
	last_modified DATETIME NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(category_id) REFERENCES categories (id)
);
CREATE INDEX ix_promotions_category_id ON promotions (category_id);
CREATE INDEX ix_promotions_last_modified ON promotions (last_modified);
CREATE TABLE products (
	id INTEGER NOT NULL,
	barcode VARCHAR(50) NOT NULL,
	name_en VARCHAR(200) NOT NULL,
	name_si VARCHAR(200),
	name_ta VARCHAR(200),
	price NUMERIC(12, 2) NOT NULL,
	cost NUMERIC(12, 2) NOT NULL,
	stock_qty NUMERIC(10, 3) NOT NULL,
	is_weighted BOOLEAN NOT NULL,
	is_composite BOOLEAN NOT NULL,
	is_service BOOLEAN NOT NULL,
	price_change_allowed BOOLEAN NOT NULL,
	is_age_restricted BOOLEAN NOT NULL,
	reorder_point NUMERIC(10, 3) NOT NULL,
	preferred_qty NUMERIC(10, 3) NOT NULL,
	image_path VARCHAR(500),
	category_id INTEGER,
	parent_id INTEGER,
	default_supplier_id INTEGER,
	unit_id INTEGER,
	is_active BOOLEAN NOT NULL,
	version_id INTEGER NOT NULL,
	last_modified DATETIME NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(category_id) REFERENCES categories (id),
	FOREIGN KEY(parent_id) REFERENCES products (id),
	FOREIGN KEY(default_supplier_id) REFERENCES suppliers (id),
	FOREIGN KEY(unit_id) REFERENCES units (id)
);
CREATE INDEX ix_products_last_modified ON products (last_modified);
CREATE UNIQUE INDEX ix_products_barcode ON products (barcode);
CREATE INDEX ix_products_category_id ON products (category_id);
CREATE TABLE customers (
	id INTEGER NOT NULL,
	name VARCHAR(100) NOT NULL,
	company_name VARCHAR(100),
	is_company BOOLEAN NOT NULL,
	phone VARCHAR(20),
	email VARCHAR(100),
	address VARCHAR(200),
	vat_number VARCHAR(50),
	tax_id VARCHAR(50),
	credit_limit NUMERIC(12, 2) NOT NULL,
	current_debt NUMERIC(12, 2) NOT NULL,
	payment_terms INTEGER NOT NULL,
	loyalty_points INTEGER NOT NULL,
	loyalty_card_code VARCHAR(50),
	is_active BOOLEAN NOT NULL,
	price_list_id INTEGER,
	last_modified DATETIME NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(price_list_id) REFERENCES price_lists (id)
);
CREATE INDEX ix_customers_last_modified ON customers (last_modified);
CREATE UNIQUE INDEX ix_customers_phone ON customers (phone);
CREATE UNIQUE INDEX ix_customers_loyalty_card_code ON customers (loyalty_card_code);
CREATE TABLE product_suppliers (
	product_id INTEGER NOT NULL,
	supplier_id INTEGER NOT NULL,
	PRIMARY KEY (product_id, supplier_id),
	FOREIGN KEY(product_id) REFERENCES products (id),
	FOREIGN KEY(supplier_id) REFERENCES suppliers (id)
);
CREATE TABLE price_list_items (
	id INTEGER NOT NULL,
	price_list_id INTEGER NOT NULL,
	product_id INTEGER NOT NULL,
	price NUMERIC(12, 2) NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_pricelist_product UNIQUE (price_list_id, product_id),
	FOREIGN KEY(price_list_id) REFERENCES price_lists (id),
	FOREIGN KEY(product_id) REFERENCES products (id)
);
CREATE TABLE documents (
	id INTEGER NOT NULL,
	document_number VARCHAR(50) NOT NULL,
	type VARCHAR(20) NOT NULL,
	date DATETIME NOT NULL,
	user_id INTEGER NOT NULL,
	status VARCHAR(20) NOT NULL,
	reference_external VARCHAR(100),
	void_reason_id INTEGER,
	terminal_id VARCHAR(50),
	origin_terminal_id VARCHAR(50),
	synced BOOLEAN NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (document_number),
	FOREIGN KEY(user_id) REFERENCES users (id),
	FOREIGN KEY(void_reason_id) REFERENCES void_reasons (id)
);
CREATE INDEX ix_documents_terminal_id ON documents (terminal_id);
CREATE INDEX ix_documents_origin_terminal_id ON documents (origin_terminal_id);
CREATE INDEX ix_documents_date ON documents (date);
CREATE INDEX ix_documents_status ON documents (status);
CREATE INDEX ix_documents_synced ON documents (synced);
CREATE INDEX ix_documents_type ON documents (type);
CREATE INDEX ix_documents_user_id ON documents (user_id);
CREATE TABLE customer_contacts (
	id INTEGER NOT NULL,
	customer_id INTEGER NOT NULL,
	name VARCHAR(100) NOT NULL,
	role VARCHAR(50),
	phone VARCHAR(20),
	email VARCHAR(100),
	PRIMARY KEY (id),
	FOREIGN KEY(customer_id) REFERENCES customers (id)
);
CREATE TABLE composite_items (
	id INTEGER NOT NULL,
	parent_product_id INTEGER NOT NULL,
	child_product_id INTEGER NOT NULL,
	qty NUMERIC(10, 3) NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(parent_product_id) REFERENCES products (id),
	FOREIGN KEY(child_product_id) REFERENCES products (id)
);
CREATE TABLE audit_logs (
	id INTEGER NOT NULL,
	user_id INTEGER NOT NULL,
	action VARCHAR(100) NOT NULL,
	event_type VARCHAR(50) NOT NULL,
	terminal_id VARCHAR(50),
	details VARCHAR,
	timestamp DATETIME NOT NULL,
	synced BOOLEAN NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(user_id) REFERENCES users (id)
);
CREATE INDEX ix_audit_logs_synced ON audit_logs (synced);
CREATE TABLE inventory_logs (
	id INTEGER NOT NULL,
	product_id INTEGER NOT NULL,
	qty_change NUMERIC(10, 3) NOT NULL,
	new_qty NUMERIC(10, 3) NOT NULL,
	reason VARCHAR(200) NOT NULL,
	user_id INTEGER NOT NULL,
	timestamp DATETIME NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(product_id) REFERENCES products (id),
	FOREIGN KEY(user_id) REFERENCES users (id)
);
CREATE TABLE shifts (
	id INTEGER NOT NULL,
	user_id INTEGER NOT NULL,
	start_time DATETIME NOT NULL,
	end_time DATETIME,
	starting_cash NUMERIC(12, 2) NOT NULL,
	expected_cash NUMERIC(12, 2),
	actual_cash NUMERIC(12, 2),
	status VARCHAR(20) NOT NULL,
	terminal_id VARCHAR(50),
	synced BOOLEAN NOT NULL,
	reason_category VARCHAR(20),
	notes VARCHAR(500),
	PRIMARY KEY (id),
	FOREIGN KEY(user_id) REFERENCES users (id)
);
CREATE INDEX ix_shifts_status ON shifts (status);
CREATE INDEX ix_shifts_synced ON shifts (synced);
CREATE INDEX ix_shifts_terminal_id ON shifts (terminal_id);
CREATE INDEX ix_shifts_user_id ON shifts (user_id);
CREATE TABLE suspended_transactions (
	id INTEGER NOT NULL,
	timestamp DATETIME NOT NULL,
	data VARCHAR NOT NULL,
	note VARCHAR(200),
	customer_id INTEGER,
	PRIMARY KEY (id),
	FOREIGN KEY(customer_id) REFERENCES customers (id)
);
CREATE INDEX ix_suspended_transactions_customer_id ON suspended_transactions (customer_id);
CREATE TABLE customer_payments (
	id INTEGER NOT NULL,
	customer_id INTEGER NOT NULL,
	amount NUMERIC(12, 2) NOT NULL,
	payment_method VARCHAR(20) NOT NULL,
	reference VARCHAR(100),
	note VARCHAR(200),
	user_id INTEGER NOT NULL,
	timestamp DATETIME NOT NULL,
	synced BOOLEAN NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(customer_id) REFERENCES customers (id),
	FOREIGN KEY(user_id) REFERENCES users (id)
);
CREATE INDEX ix_customer_payments_synced ON customer_payments (synced);
CREATE INDEX ix_customer_payments_timestamp ON customer_payments (timestamp);
CREATE INDEX ix_customer_payments_customer_id ON customer_payments (customer_id);
CREATE TABLE customer_ledger (
	id INTEGER NOT NULL,
	customer_id INTEGER NOT NULL,
	entry_type VARCHAR(20) NOT NULL,
	amount NUMERIC(12, 2) NOT NULL,
	balance_after NUMERIC(12, 2) NOT NULL,
	reference_id INTEGER,
	reference_doc VARCHAR(50),
	note VARCHAR(200),
	user_id INTEGER NOT NULL,
	timestamp DATETIME NOT NULL,
	synced BOOLEAN NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(customer_id) REFERENCES customers (id),
	FOREIGN KEY(user_id) REFERENCES users (id)
);
CREATE INDEX ix_customer_ledger_synced ON customer_ledger (synced);
CREATE INDEX ix_customer_ledger_timestamp ON customer_ledger (timestamp);
CREATE INDEX ix_customer_ledger_customer_id ON customer_ledger (customer_id);
CREATE TABLE supplier_payments (
	id INTEGER NOT NULL,
	supplier_id INTEGER NOT NULL,
	amount NUMERIC(12, 2) NOT NULL,
	payment_method VARCHAR(20) NOT NULL,
	reference VARCHAR(100),
	note VARCHAR(200),
	user_id INTEGER NOT NULL,
	timestamp DATETIME NOT NULL,
	synced BOOLEAN NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(supplier_id) REFERENCES suppliers (id),
	FOREIGN KEY(user_id) REFERENCES users (id)
);
CREATE INDEX ix_supplier_payments_synced ON supplier_payments (synced);
CREATE INDEX ix_supplier_payments_timestamp ON supplier_payments (timestamp);
CREATE INDEX ix_supplier_payments_supplier_id ON supplier_payments (supplier_id);
CREATE TABLE supplier_ledger (
	id INTEGER NOT NULL,
	supplier_id INTEGER NOT NULL,
	entry_type VARCHAR(20) NOT NULL,
	amount NUMERIC(12, 2) NOT NULL,
	balance_after NUMERIC(12, 2) NOT NULL,
	reference_id INTEGER,
	reference_doc VARCHAR(50),
	note VARCHAR(200),
	user_id INTEGER NOT NULL,
	timestamp DATETIME NOT NULL,
	synced BOOLEAN NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(supplier_id) REFERENCES suppliers (id),
	FOREIGN KEY(user_id) REFERENCES users (id)
);
CREATE INDEX ix_supplier_ledger_synced ON supplier_ledger (synced);
CREATE INDEX ix_supplier_ledger_timestamp ON supplier_ledger (timestamp);
CREATE INDEX ix_supplier_ledger_supplier_id ON supplier_ledger (supplier_id);
CREATE TABLE sales (
	id INTEGER NOT NULL,
	customer_id INTEGER,
	total_amount NUMERIC(12, 2) NOT NULL,
	tax_vat NUMERIC(12, 2) NOT NULL,
	tax_sscl NUMERIC(12, 2) NOT NULL,
	net_revenue NUMERIC(12, 2) NOT NULL,
	additional_discount_type VARCHAR(20) NOT NULL,
	additional_discount_value NUMERIC(12, 2) NOT NULL,
	payment_method VARCHAR(20) NOT NULL,
	refund_of_sale_id INTEGER,
	PRIMARY KEY (id),
	FOREIGN KEY(id) REFERENCES documents (id),
	FOREIGN KEY(customer_id) REFERENCES customers (id),
	FOREIGN KEY(refund_of_sale_id) REFERENCES sales (id)
);
CREATE INDEX ix_sales_customer_id ON sales (customer_id);
CREATE TABLE purchase_orders (
	id INTEGER NOT NULL,
	supplier_id INTEGER NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(id) REFERENCES documents (id),
	FOREIGN KEY(supplier_id) REFERENCES suppliers (id)
);
CREATE TABLE stock_movements (
	id INTEGER NOT NULL,
	product_id INTEGER NOT NULL,
	user_id INTEGER NOT NULL,
	timestamp DATETIME NOT NULL,
	qty_change NUMERIC(10, 3) NOT NULL,
	balance_after NUMERIC(10, 3) NOT NULL,
	document_id INTEGER,
	type VARCHAR(20) NOT NULL,
	terminal_id VARCHAR(50),
	synced BOOLEAN NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(product_id) REFERENCES products (id),
	FOREIGN KEY(user_id) REFERENCES users (id),
	FOREIGN KEY(document_id) REFERENCES documents (id)
);
CREATE INDEX ix_stock_movements_timestamp ON stock_movements (timestamp);
CREATE INDEX ix_stock_movements_synced ON stock_movements (synced);
CREATE INDEX ix_stock_movements_terminal_id ON stock_movements (terminal_id);
CREATE INDEX ix_stock_movements_product_id ON stock_movements (product_id);
CREATE TABLE cash_movements (
	id INTEGER NOT NULL,
	shift_id INTEGER,
	user_id INTEGER NOT NULL,
	type VARCHAR(20) NOT NULL,
	amount NUMERIC(12, 2) NOT NULL,
	reason VARCHAR(200) NOT NULL,
	timestamp DATETIME NOT NULL,
	synced BOOLEAN NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(shift_id) REFERENCES shifts (id),
	FOREIGN KEY(user_id) REFERENCES users (id)
);
CREATE INDEX ix_cash_movements_synced ON cash_movements (synced);
CREATE INDEX ix_cash_movements_shift_id ON cash_movements (shift_id);
CREATE TABLE stock_counts (
	id INTEGER NOT NULL,
	note VARCHAR(200),
	total_variance_value NUMERIC(12, 2) NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(id) REFERENCES documents (id)
);
CREATE TABLE purchases (
	id INTEGER NOT NULL,
	supplier_id INTEGER NOT NULL,
	total_cost NUMERIC(12, 2) NOT NULL,
	input_vat NUMERIC(12, 2) NOT NULL,
	purchase_order_id INTEGER,
	PRIMARY KEY (id),
	FOREIGN KEY(id) REFERENCES documents (id),
	FOREIGN KEY(supplier_id) REFERENCES suppliers (id),
	FOREIGN KEY(purchase_order_id) REFERENCES purchase_orders (id)
);
CREATE TABLE proformas (
	id INTEGER NOT NULL,
	customer_id INTEGER,
	total_amount NUMERIC(12, 2) NOT NULL,
	tax_vat NUMERIC(12, 2) NOT NULL,
	tax_sscl NUMERIC(12, 2) NOT NULL,
	validity_days INTEGER NOT NULL,
	expiry_date DATE,
	converted_sale_id INTEGER,
	notes TEXT,
	PRIMARY KEY (id),
	FOREIGN KEY(id) REFERENCES documents (id),
	FOREIGN KEY(customer_id) REFERENCES customers (id),
	FOREIGN KEY(converted_sale_id) REFERENCES sales (id)
);
CREATE TABLE sale_items (
	id INTEGER NOT NULL,
	sale_id INTEGER NOT NULL,
	product_id INTEGER NOT NULL,
	qty NUMERIC(10, 3) NOT NULL,
	unit_price NUMERIC(12, 2) NOT NULL,
	original_price NUMERIC(12, 2) NOT NULL,
	discount_type VARCHAR(20) NOT NULL,
	discount_value NUMERIC(12, 2) NOT NULL,
	is_manual_price BOOLEAN NOT NULL,
	subtotal NUMERIC(12, 2) NOT NULL,
	notes VARCHAR(500),
	PRIMARY KEY (id),
	FOREIGN KEY(sale_id) REFERENCES sales (id),
	FOREIGN KEY(product_id) REFERENCES products (id)
);
CREATE INDEX ix_sale_items_product_id ON sale_items (product_id);
CREATE INDEX ix_sale_items_sale_id ON sale_items (sale_id);
CREATE TABLE sale_payments (
	id INTEGER NOT NULL,
	sale_id INTEGER NOT NULL,
	payment_method VARCHAR(20) NOT NULL,
	amount NUMERIC(12, 2) NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(sale_id) REFERENCES sales (id)
);
CREATE INDEX ix_sale_payments_sale_id ON sale_payments (sale_id);
CREATE TABLE purchase_order_items (
	id INTEGER NOT NULL,
	purchase_order_id INTEGER NOT NULL,
	product_id INTEGER NOT NULL,
	qty_ordered NUMERIC(10, 3) NOT NULL,
	qty_received NUMERIC(10, 3) NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(purchase_order_id) REFERENCES purchase_orders (id),
	FOREIGN KEY(product_id) REFERENCES products (id)
);
CREATE INDEX ix_purchase_order_items_product_id ON purchase_order_items (product_id);
CREATE INDEX ix_purchase_order_items_purchase_order_id ON purchase_order_items (purchase_order_id);
CREATE TABLE stock_count_items (
	id INTEGER NOT NULL,
	stock_count_id INTEGER NOT NULL,
	product_id INTEGER NOT NULL,
	expected_qty NUMERIC(10, 3) NOT NULL,
	counted_qty NUMERIC(10, 3),
	variance_qty NUMERIC(10, 3),
	variance_value NUMERIC(12, 2),
	PRIMARY KEY (id),
	FOREIGN KEY(stock_count_id) REFERENCES stock_counts (id),
	FOREIGN KEY(product_id) REFERENCES products (id)
);
CREATE INDEX ix_stock_count_items_stock_count_id ON stock_count_items (stock_count_id);
CREATE TABLE proforma_items (
	id INTEGER NOT NULL,
	proforma_id INTEGER NOT NULL,
	product_id INTEGER NOT NULL,
	product_name VARCHAR(200) NOT NULL,
	quantity NUMERIC(10, 3) NOT NULL,
	unit_price NUMERIC(12, 2) NOT NULL,
	discount_type VARCHAR(20) NOT NULL,
	discount_value NUMERIC(12, 2) NOT NULL,
	line_total NUMERIC(12, 2) NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(proforma_id) REFERENCES proformas (id),
	FOREIGN KEY(product_id) REFERENCES products (id)
);
CREATE TABLE purchase_items (
	id INTEGER NOT NULL,
	purchase_id INTEGER NOT NULL,
	product_id INTEGER NOT NULL,
	qty_received NUMERIC(10, 3) NOT NULL,
	unit_cost NUMERIC(12, 2) NOT NULL,
	purchase_order_item_id INTEGER,
	PRIMARY KEY (id),
	FOREIGN KEY(purchase_id) REFERENCES purchases (id),
	FOREIGN KEY(product_id) REFERENCES products (id),
	FOREIGN KEY(purchase_order_item_id) REFERENCES purchase_order_items (id)
);
CREATE INDEX ix_purchase_items_product_id ON purchase_items (product_id);
CREATE INDEX ix_purchase_items_purchase_id ON purchase_items (purchase_id);
