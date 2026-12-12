-- Stowmesh — schéma v4 pre PostgreSQL 15+ (popis: docs/data-model.md, rozhodnutia Z…: docs/decisions.md).
-- Zdroj pravdy (nič sa negeneruje). Každú zmenu urobiť aj v schema.mssql.sql;
-- tests/test_schema_parity.py porovná katalógy oboch databáz po inštalácii.

CREATE SCHEMA IF NOT EXISTS stowmesh;

CREATE SEQUENCE stowmesh.wave_no_seq START WITH 1;

-- Z31: kódy nálepiek iba z jednej číselnej rady (dve tlačiarne nedostanú rovnaký kód)
CREATE SEQUENCE stowmesh.tag_code_seq START WITH 1;

CREATE TABLE stowmesh.warehouse (
    id SMALLINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    code VARCHAR(10) NOT NULL,
    name VARCHAR(200) NOT NULL,
    time_zone VARCHAR(64) DEFAULT 'Europe/Bratislava' NOT NULL,
    CONSTRAINT warehouse_pkey PRIMARY KEY (id),
    CONSTRAINT warehouse_ck1 CHECK (code ~ '^[A-Z0-9_]{1,10}$'),
    CONSTRAINT warehouse_code_key UNIQUE (code)
);

-- Z21, Z30, Z31, Z35: nastavenia, ktoré si určí zákazník (percento priebežnej inventúry, prah prebytku, …)
CREATE TABLE stowmesh.setting (
    warehouse_id SMALLINT NOT NULL,
    name VARCHAR(40) NOT NULL,
    value VARCHAR(200) NOT NULL,
    CONSTRAINT setting_pkey PRIMARY KEY (warehouse_id, name),
    CONSTRAINT setting_ck1 CHECK (name IN ('pick_count_pct', 'surplus_pct', 'surplus_qty', 'low_qty_confirm', 'tags_enabled',
                                          'signal_half_life_days', 'recount_daily', 'recount_min_score', 'later_limit',
                                          'live', 'pick_count_cooldown_days', 'returns_unannounced',
                                          'return_damaged_hold', 'receipt_damaged_hold', 'pick_grouping', 'pick_group_key', 'pick_release',
                                          'pick_assign', 'pick_abandon_min', 'route_start', 'route_end', 'pick_alloc',
                                          'pick_alloc_days', 'pick_min_life_days', 'pick_stop_s', 'pick_speed_mps', 'route_version',
                                          'issue_unannounced', 'loan_days')),
    CONSTRAINT setting_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
);

CREATE TABLE stowmesh.owner (
    id SMALLINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    CONSTRAINT owner_pkey PRIMARY KEY (id),
    CONSTRAINT owner_code_key UNIQUE (code)
);

CREATE TABLE stowmesh.hold_code (
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    CONSTRAINT hold_code_pkey PRIMARY KEY (code),
    CONSTRAINT hold_code_ck1 CHECK (code ~ '^[A-Z_]{1,20}$')
);

CREATE TABLE stowmesh.return_reason (
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    CONSTRAINT return_reason_pkey PRIMARY KEY (code)
);

-- Z63: dôvod výdaja bez dokladu z ERP (poškodené, vzorka, vlastná spotreba, strata …)
CREATE TABLE stowmesh.issue_reason (
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    CONSTRAINT issue_reason_pkey PRIMARY KEY (code)
);

CREATE TABLE stowmesh.app_user (
    id INTEGER GENERATED ALWAYS AS IDENTITY (START WITH 1),
    login VARCHAR(64) NOT NULL,
    display_name VARCHAR(200) NOT NULL,
    lang VARCHAR(3) CONSTRAINT app_user_lang_check CHECK (lang ~ '^[a-z]{2,3}$'),   -- ISO 639; NULL = language of the device
    pin_hash VARCHAR(200),
    badge VARCHAR(64),   -- code of the personal card: scanned at login instead of typing the login (the PIN stays)
    is_active BOOLEAN DEFAULT true NOT NULL,
    CONSTRAINT app_user_pkey PRIMARY KEY (id),
    CONSTRAINT app_user_login_key UNIQUE (login)
);

CREATE UNIQUE INDEX app_user_badge ON stowmesh.app_user (badge) WHERE badge IS NOT NULL;

-- Z64: držiteľ výpožičky — meno (voľný text) a jedinečný identifikátor (osobné číslo, karta, IČO), voliteľne používateľ
CREATE TABLE stowmesh.borrower (
    id INTEGER GENERATED ALWAYS AS IDENTITY (START WITH 1),
    ident VARCHAR(64) NOT NULL,
    name VARCHAR(200) NOT NULL,
    user_id INTEGER,
    note VARCHAR(500),
    is_active BOOLEAN DEFAULT true NOT NULL,
    CONSTRAINT borrower_pkey PRIMARY KEY (id),
    CONSTRAINT borrower_ident_key UNIQUE (ident),
    CONSTRAINT borrower_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id)
);

-- Z56 (K13): chybné PIN na login (aj neexistujúci) a na zariadenie v okne do window_until; subject = 'login:…' alebo 'device:…'
CREATE TABLE stowmesh.pin_throttle (
    subject VARCHAR(80) NOT NULL,
    failures SMALLINT DEFAULT '0' NOT NULL CONSTRAINT pin_throttle_failures_check CHECK (failures >= 0),
    locked_until TIMESTAMP WITH TIME ZONE,
    window_until TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pin_throttle_pkey PRIMARY KEY (subject)
);

CREATE TABLE stowmesh.device (
    id INTEGER GENERATED ALWAYS AS IDENTITY (START WITH 1),
    code VARCHAR(40) NOT NULL,
    kind VARCHAR(20) NOT NULL CONSTRAINT device_kind_check CHECK (kind IN ('scanner', 'printer', 'pc', 'scale', 'integration')),
    last_seen TIMESTAMP WITH TIME ZONE,
    CONSTRAINT device_pkey PRIMARY KEY (id),
    CONSTRAINT device_code_key UNIQUE (code)
);

CREATE TABLE stowmesh.status_transition (
    entity VARCHAR(40) NOT NULL,
    from_status VARCHAR(20) NOT NULL,
    to_status VARCHAR(20) NOT NULL,
    CONSTRAINT status_transition_pkey PRIMARY KEY (entity, from_status, to_status)
);

CREATE TABLE stowmesh.parcel_type (
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    tare_kg NUMERIC(8, 3) DEFAULT '0' NOT NULL CONSTRAINT parcel_type_tare_kg_check CHECK (tare_kg >= 0),
    volume_l NUMERIC(10, 3) CONSTRAINT parcel_type_volume_l_check CHECK (volume_l > 0),
    max_kg NUMERIC(8, 3) CONSTRAINT parcel_type_max_kg_check CHECK (max_kg > 0),
    CONSTRAINT parcel_type_pkey PRIMARY KEY (code)
);

-- docs/behaviour.md 3.5: spôsob presunu (pešo, vozík, VZV, auto …); zoznam si určí prevádzka
CREATE TABLE stowmesh.travel_mode (
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    speed_mps NUMERIC(6, 2) NOT NULL CONSTRAINT travel_mode_speed_mps_check CHECK (speed_mps > 0),
    CONSTRAINT travel_mode_pkey PRIMARY KEY (code),
    CONSTRAINT travel_mode_ck1 CHECK (code ~ '^[A-Za-z0-9_]{1,20}$')
);

-- docs/behaviour.md 3.5: typ vozíka (priehradky pri cluster, limity); vozík = lokácia druhu cart s typom
CREATE TABLE stowmesh.cart_type (
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    slots SMALLINT NOT NULL CONSTRAINT cart_type_slots_check CHECK (slots BETWEEN 1 AND 99),
    max_volume_l NUMERIC(10, 3) CONSTRAINT cart_type_max_volume_l_check CHECK (max_volume_l > 0),
    max_weight_kg NUMERIC(10, 3) CONSTRAINT cart_type_max_weight_kg_check CHECK (max_weight_kg > 0),
    travel_mode VARCHAR(20),
    CONSTRAINT cart_type_pkey PRIMARY KEY (code),
    CONSTRAINT cart_type_travel_mode_fkey FOREIGN KEY(travel_mode) REFERENCES stowmesh.travel_mode (code)
);

CREATE TABLE stowmesh.zone (
    id INTEGER GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    code VARCHAR(10) NOT NULL,
    name VARCHAR(200) NOT NULL,
    CONSTRAINT zone_pkey PRIMARY KEY (id),
    CONSTRAINT zone_warehouse_id_code_key UNIQUE (warehouse_id, code),
    CONSTRAINT zone_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT zone_ck1 CHECK (length(code) BETWEEN 1 AND 10),
    CONSTRAINT zone_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
);

CREATE TABLE stowmesh.item (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    owner_id SMALLINT NOT NULL,
    sku VARCHAR(40) NOT NULL,
    name VARCHAR(200) NOT NULL,
    uom VARCHAR(10) DEFAULT 'ks' NOT NULL,
    weight_kg NUMERIC(10, 3) CONSTRAINT item_weight_kg_check CHECK (weight_kg >= 0),
    volume_l NUMERIC(10, 3) CONSTRAINT item_volume_l_check CHECK (volume_l >= 0),
    tag_tracked BOOLEAN DEFAULT false NOT NULL,
    fragile BOOLEAN DEFAULT false NOT NULL,
    is_active BOOLEAN DEFAULT true NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT item_pkey PRIMARY KEY (id),
    CONSTRAINT item_owner_id_sku_key UNIQUE (owner_id, sku),
    CONSTRAINT item_id_owner_id_key UNIQUE (id, owner_id),
    CONSTRAINT item_ck1 CHECK (length(sku) BETWEEN 1 AND 40),
    CONSTRAINT item_owner_id_fkey FOREIGN KEY(owner_id) REFERENCES stowmesh.owner (id)
);

CREATE TABLE stowmesh.erp_system (
    id SMALLINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    code VARCHAR(20) NOT NULL,
    adapter VARCHAR(40) NOT NULL,
    owner_id SMALLINT NOT NULL,
    CONSTRAINT erp_system_pkey PRIMARY KEY (id),
    CONSTRAINT erp_system_id_owner_id_key UNIQUE (id, owner_id),
    CONSTRAINT erp_system_code_key UNIQUE (code),
    CONSTRAINT erp_system_owner_id_fkey FOREIGN KEY(owner_id) REFERENCES stowmesh.owner (id)
);

CREATE TABLE stowmesh.user_role (
    user_id INTEGER NOT NULL,
    role VARCHAR(20) NOT NULL CONSTRAINT user_role_role_check CHECK (role IN ('picker', 'receiver', 'counter', 'packer', 'supervisor', 'office', 'admin', 'integration', 'lender')),
    CONSTRAINT user_role_pkey PRIMARY KEY (user_id, role),
    CONSTRAINT user_role_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id) ON DELETE CASCADE
);

CREATE TABLE stowmesh.work_session (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    user_id INTEGER NOT NULL,
    device_id INTEGER NOT NULL,
    started_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    ended_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT work_session_pkey PRIMARY KEY (id),
    CONSTRAINT work_session_owner_key UNIQUE (id, device_id, user_id),
    CONSTRAINT work_session_ck1 CHECK (ended_at IS NULL OR ended_at >= started_at),
    CONSTRAINT work_session_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT work_session_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id)
);

CREATE UNIQUE INDEX work_session_open ON stowmesh.work_session (device_id) WHERE ended_at IS NULL;

-- API: prístupový token (v databáze iba SHA-256 odtlačok). Zariadenie bez používateľa sa smie iba prihlásiť;
-- s používateľom bez relácie = služobný účet (ERP, kancelária); s reláciou = človek prihlásený na zariadení.
-- erp_system_id: služobný účet adaptéra ERP smie inbox, outbox a doklady iba svojho systému ERP.
CREATE TABLE stowmesh.api_token (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    token_hash CHAR(64) NOT NULL,
    device_id INTEGER NOT NULL,
    user_id INTEGER,
    session_id BIGINT,
    erp_system_id SMALLINT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE,
    revoked_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT api_token_pkey PRIMARY KEY (id),
    CONSTRAINT api_token_token_hash_key UNIQUE (token_hash),
    CONSTRAINT api_token_ck1 CHECK (session_id IS NULL OR user_id IS NOT NULL),
    CONSTRAINT api_token_ck2 CHECK (erp_system_id IS NULL OR (user_id IS NOT NULL AND session_id IS NULL)),
    CONSTRAINT api_token_erp_system_id_fkey FOREIGN KEY(erp_system_id) REFERENCES stowmesh.erp_system (id),
    CONSTRAINT api_token_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT api_token_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    -- Z57 (K26): token relácie patrí zariadeniu a používateľovi tej relácie
    CONSTRAINT api_token_session_id_fkey FOREIGN KEY(session_id, device_id, user_id)
        REFERENCES stowmesh.work_session (id, device_id, user_id)
);

CREATE INDEX api_token_session ON stowmesh.api_token (session_id);

-- docs/behaviour.md 3.5: šablóna vlny = kedy sa uvoľní (ručne, v časoch, pri počte, priebežne, podľa odvozu).
-- Ktoré výdajky do nej patria, určujú pravidlá vychystávania (pick_rule, parameter wave).
CREATE TABLE stowmesh.wave_template (
    id INTEGER GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    release_mode VARCHAR(20) NOT NULL CONSTRAINT wave_template_release_mode_check CHECK (release_mode IN ('manual', 'scheduled', 'count', 'continuous', 'carrier')),
    times VARCHAR(200),
    days VARCHAR(7),
    min_orders INTEGER CONSTRAINT wave_template_min_orders_check CHECK (min_orders > 0),
    max_wait_min INTEGER CONSTRAINT wave_template_max_wait_min_check CHECK (max_wait_min > 0),
    lead_min INTEGER CONSTRAINT wave_template_lead_min_check CHECK (lead_min >= 0),
    carrier_code VARCHAR(20),
    is_active BOOLEAN DEFAULT true NOT NULL,
    last_fired_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT wave_template_pkey PRIMARY KEY (id),
    CONSTRAINT wave_template_warehouse_id_code_key UNIQUE (warehouse_id, code),
    CONSTRAINT wave_template_ck1 CHECK (days IS NULL OR days ~ '^[1-7]{1,7}$'),
    CONSTRAINT wave_template_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
);

-- docs/behaviour.md 3.5: plán odvozov prepravcov (použije sa, keď doklad z ERP nemá čas odoslania)
CREATE TABLE stowmesh.carrier_departure (
    id INTEGER GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    carrier_code VARCHAR(20) NOT NULL,
    days VARCHAR(7),
    depart_time CHAR(5) NOT NULL,
    lead_min INTEGER DEFAULT '60' NOT NULL CONSTRAINT carrier_departure_lead_min_check CHECK (lead_min >= 0),
    CONSTRAINT carrier_departure_pkey PRIMARY KEY (id),
    CONSTRAINT carrier_departure_ck1 CHECK (days IS NULL OR days ~ '^[1-7]{1,7}$'),
    CONSTRAINT carrier_departure_ck2 CHECK (depart_time ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'),
    CONSTRAINT carrier_departure_warehouse_id_carrier_code_depart_time_key UNIQUE (warehouse_id, carrier_code, depart_time),
    CONSTRAINT carrier_departure_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
);

-- docs/behaviour.md 3.5: vlna = skupina výdajok uvoľnená naraz (aj priebežné uvoľnenie zakladá vlnu — spätná stopa)
CREATE TABLE stowmesh.wave (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    wave_no BIGINT DEFAULT nextval('stowmesh.wave_no_seq') NOT NULL,
    template_id INTEGER,
    release_mode VARCHAR(20) DEFAULT 'manual' NOT NULL CONSTRAINT wave_release_mode_check CHECK (release_mode IN ('manual', 'scheduled', 'count', 'continuous', 'carrier')),
    status VARCHAR(20) DEFAULT 'open' NOT NULL CONSTRAINT wave_status_check CHECK (status IN ('open', 'released', 'picking', 'done', 'cancelled')),
    cancel_reason VARCHAR(500),
    cutoff_at TIMESTAMP WITH TIME ZONE,
    created_by INTEGER,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    released_by INTEGER,
    released_at TIMESTAMP WITH TIME ZONE,
    done_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT wave_pkey PRIMARY KEY (id),
    CONSTRAINT wave_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT wave_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT wave_template_id_fkey FOREIGN KEY(template_id) REFERENCES stowmesh.wave_template (id),
    CONSTRAINT wave_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT wave_released_by_fkey FOREIGN KEY(released_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT wave_ck1 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT wave_ck2 CHECK (status = 'open' OR status = 'cancelled' OR released_at IS NOT NULL),
    CONSTRAINT wave_wave_no_key UNIQUE (wave_no)
);

CREATE INDEX wave_live ON stowmesh.wave (warehouse_id, status) WHERE status IN ('open', 'released', 'picking');

-- docs/behaviour.md 3.5: zásielka = výdajky s rovnakým kľúčom (pick_group_key) pri zlučovaní pick a vyššom.
-- group_key = odtlačok kľúča (SHA-256); otvorená zásielka s kľúčom je najviac jedna, výdajky ďalších vĺn sa k nej
-- pridajú. handling_unit a parcel: zásielka odchádza celá naraz, carrier_doc_no = doklad prepravcu.
CREATE TABLE stowmesh.shipment (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    group_key CHAR(64) NOT NULL,
    merge_level VARCHAR(20) NOT NULL CONSTRAINT shipment_merge_level_check CHECK (merge_level IN ('pick', 'handling_unit', 'parcel')),
    carrier_code VARCHAR(20),
    status VARCHAR(20) DEFAULT 'open' NOT NULL CONSTRAINT shipment_status_check CHECK (status IN ('open', 'shipped', 'cancelled')),
    cancel_reason VARCHAR(500),
    carrier_doc_no VARCHAR(64),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    shipped_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT shipment_pkey PRIMARY KEY (id),
    CONSTRAINT shipment_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT shipment_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT shipment_ck1 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT shipment_ck2 CHECK (((shipped_at IS NOT NULL) AND (status = 'shipped')) OR (NOT (shipped_at IS NOT NULL) AND NOT (status = 'shipped')))
);

CREATE UNIQUE INDEX shipment_open_key ON stowmesh.shipment (warehouse_id, group_key) WHERE status = 'open';

-- docs/behaviour.md 3.5: priestorový celok — strom ľubovoľnej hĺbky (areál → budova → hala → ulička …), úrovne si
-- sklad pomenuje sám (level_name). inner_rule = ako sa odvodí vnútro celku, kým ho sklad nezadá grafom:
-- graph (uzly a hrany), fixed (pevný čas/metre), sequence (walk_seq × krok), coords (súradnice lokácií a uzlov).
CREATE TABLE stowmesh.space (
    id INTEGER GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    parent_id INTEGER,
    code VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    level_name VARCHAR(40) NOT NULL,
    inner_rule VARCHAR(20) DEFAULT 'graph' NOT NULL CONSTRAINT space_inner_rule_check CHECK (inner_rule IN ('graph', 'fixed', 'sequence', 'coords')),
    inner_params JSONB DEFAULT '{}' NOT NULL,
    stop_s NUMERIC(8, 1) CONSTRAINT space_stop_s_check CHECK (stop_s >= 0),
    CONSTRAINT space_pkey PRIMARY KEY (id),
    CONSTRAINT space_inner_params_json CHECK (jsonb_typeof(inner_params) = 'object'),
    CONSTRAINT space_warehouse_id_code_key UNIQUE (warehouse_id, code),
    CONSTRAINT space_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT space_ck1 CHECK (code ~ '^[A-Z0-9_-]{1,20}$'),
    CONSTRAINT space_ck2 CHECK (parent_id IS NULL OR parent_id <> id),
    CONSTRAINT space_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT space_parent_id_warehouse_id_fkey FOREIGN KEY(parent_id, warehouse_id) REFERENCES stowmesh.space (id, warehouse_id)
);

CREATE INDEX space_parent ON stowmesh.space (parent_id) WHERE parent_id IS NOT NULL;

-- Z29/Z31: nálepka (označený tovar) = lokácia druhu 'tag' vnorená v lokácii regálu; zónu a trasu má rodič.
-- Kód nálepky TG + 9 číslic z tag_code_seq + kontrolná číslica; iný kód taký tvar mať nesmie (E14).
CREATE TABLE stowmesh.location (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    zone_id INTEGER,
    code VARCHAR(20) NOT NULL,
    kind VARCHAR(20) NOT NULL CONSTRAINT location_kind_check CHECK (kind IN ('storage', 'pick', 'receiving', 'shipping', 'cart', 'quarantine', 'tag', 'loan')),
    parent_id BIGINT,
    parent_kind VARCHAR(20),
    tag_item_id BIGINT,
    walk_seq INTEGER,
    space_id INTEGER,
    node_id BIGINT,
    x NUMERIC(10, 2),
    y NUMERIC(10, 2),
    z NUMERIC(10, 2),
    cart_type_code VARCHAR(20),
    is_active BOOLEAN DEFAULT true NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT location_pkey PRIMARY KEY (id),
    CONSTRAINT location_warehouse_id_code_key UNIQUE (warehouse_id, code),
    CONSTRAINT location_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT location_id_kind_key UNIQUE (id, kind),
    CONSTRAINT location_id_tag_item_id_key UNIQUE (id, tag_item_id),
    CONSTRAINT location_zone_id_warehouse_id_fkey FOREIGN KEY(zone_id, warehouse_id) REFERENCES stowmesh.zone (id, warehouse_id),
    CONSTRAINT location_parent_id_warehouse_id_fkey FOREIGN KEY(parent_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT location_parent_id_parent_kind_fkey FOREIGN KEY(parent_id, parent_kind) REFERENCES stowmesh.location (id, kind),
    CONSTRAINT location_tag_item_id_fkey FOREIGN KEY(tag_item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT location_ck1 CHECK (code ~ '^[A-Z0-9-]{1,20}$'),
    CONSTRAINT location_ck2 CHECK ((kind = 'tag' AND parent_id IS NOT NULL AND parent_kind IS NOT NULL AND tag_item_id IS NOT NULL AND zone_id IS NULL)
                                OR (kind <> 'tag' AND parent_id IS NULL AND parent_kind IS NULL AND tag_item_id IS NULL AND zone_id IS NOT NULL)),
    CONSTRAINT location_ck3 CHECK (parent_kind IS NULL OR parent_kind <> 'tag'),
    CONSTRAINT location_ck4 CHECK ((kind = 'tag') = (code ~ '^TG[0-9]{10}$')),
    CONSTRAINT location_ck5 CHECK (kind <> 'tag' OR (space_id IS NULL AND node_id IS NULL AND x IS NULL AND y IS NULL AND z IS NULL)),
    CONSTRAINT location_ck7 CHECK (node_id IS NULL OR space_id IS NOT NULL),
    CONSTRAINT location_ck6 CHECK (cart_type_code IS NULL OR kind = 'cart'),
    CONSTRAINT location_space_id_warehouse_id_fkey FOREIGN KEY(space_id, warehouse_id) REFERENCES stowmesh.space (id, warehouse_id),
    CONSTRAINT location_cart_type_code_fkey FOREIGN KEY(cart_type_code) REFERENCES stowmesh.cart_type (code),
    CONSTRAINT location_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
);

CREATE INDEX location_space ON stowmesh.location (space_id) WHERE space_id IS NOT NULL;

-- E14: kód nálepky je jedinečný naprieč skladmi (štítok vytlačený pre jeden sklad použitý v inom)
CREATE UNIQUE INDEX location_tag_code ON stowmesh.location (code) WHERE kind = 'tag';

-- nálepky pod lokáciou regálu (inventúra celej lokácie, vychystanie z ľubovoľnej nálepky)
CREATE INDEX location_parent ON stowmesh.location (parent_id) WHERE parent_id IS NOT NULL;

-- docs/behaviour.md 3.5: uzol cesty v celku (dvere, koniec uličky, rampa, výťah, prestup, miesto pred regálom).
-- is_entry = vstup do celku zvonku; transfer_s = čas prestupu medzi spôsobmi presunu na tomto mieste.
-- Lokácia sa k uzlu viaže cez location.node_id (najvyšší detail: každá lokácia pri svojom uzle).
CREATE TABLE stowmesh.route_node (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    space_id INTEGER NOT NULL,
    code VARCHAR(40) NOT NULL,
    kind VARCHAR(20) DEFAULT 'point' NOT NULL CONSTRAINT route_node_kind_check CHECK (kind IN ('point', 'door', 'aisle_end', 'aisle', 'junction', 'dock', 'lift', 'parking', 'transfer')),
    is_entry BOOLEAN DEFAULT false NOT NULL,
    transfer_s NUMERIC(8, 1) CONSTRAINT route_node_transfer_s_check CHECK (transfer_s >= 0),
    x NUMERIC(10, 2),
    y NUMERIC(10, 2),
    z NUMERIC(10, 2),
    CONSTRAINT route_node_pkey PRIMARY KEY (id),
    CONSTRAINT route_node_warehouse_id_code_key UNIQUE (warehouse_id, code),
    CONSTRAINT route_node_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT route_node_space_id_warehouse_id_fkey FOREIGN KEY(space_id, warehouse_id) REFERENCES stowmesh.space (id, warehouse_id)
);

CREATE INDEX route_node_space ON stowmesh.route_node (space_id);

ALTER TABLE stowmesh.location ADD CONSTRAINT location_node_id_warehouse_id_fkey FOREIGN KEY(node_id, warehouse_id) REFERENCES stowmesh.route_node (id, warehouse_id);

CREATE INDEX location_node ON stowmesh.location (node_id) WHERE node_id IS NOT NULL;

-- hrana = cesta medzi dvoma uzlami (aj rôznych celkov): metre a/alebo sekundy, smer, povolené spôsoby presunu
-- (modes = kódy travel_mode oddelené čiarkou; prázdne = všetky)
CREATE TABLE stowmesh.route_edge (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    from_node_id BIGINT NOT NULL,
    to_node_id BIGINT NOT NULL,
    meters NUMERIC(10, 2) CONSTRAINT route_edge_meters_check CHECK (meters >= 0),
    seconds NUMERIC(10, 1) CONSTRAINT route_edge_seconds_check CHECK (seconds >= 0),
    one_way BOOLEAN DEFAULT false NOT NULL,
    modes VARCHAR(200),
    CONSTRAINT route_edge_pkey PRIMARY KEY (id),
    CONSTRAINT route_edge_from_node_id_to_node_id_key UNIQUE (from_node_id, to_node_id),
    CONSTRAINT route_edge_ck1 CHECK (from_node_id <> to_node_id),
    CONSTRAINT route_edge_ck2 CHECK (meters IS NOT NULL OR seconds IS NOT NULL),
    CONSTRAINT route_edge_from_node_id_warehouse_id_fkey FOREIGN KEY(from_node_id, warehouse_id) REFERENCES stowmesh.route_node (id, warehouse_id),
    CONSTRAINT route_edge_to_node_id_warehouse_id_fkey FOREIGN KEY(to_node_id, warehouse_id) REFERENCES stowmesh.route_node (id, warehouse_id)
);

CREATE INDEX route_edge_to ON stowmesh.route_edge (to_node_id);

CREATE TABLE stowmesh.item_barcode (
    item_id BIGINT NOT NULL,
    barcode VARCHAR(64) NOT NULL,
    CONSTRAINT item_barcode_pkey PRIMARY KEY (item_id, barcode),
    CONSTRAINT item_barcode_ck1 CHECK (length(barcode) BETWEEN 4 AND 64),
    CONSTRAINT item_barcode_ck2 CHECK (barcode !~ '^TG[0-9]{10}$'),
    CONSTRAINT item_barcode_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id) ON DELETE CASCADE
);

CREATE INDEX item_barcode_barcode ON stowmesh.item_barcode (barcode);

CREATE TABLE stowmesh.putaway_rule (
    id INTEGER GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    zone_id INTEGER,
    from_code VARCHAR(20) NOT NULL,
    to_code VARCHAR(20) NOT NULL,
    item_class VARCHAR(20),
    priority SMALLINT DEFAULT '100' NOT NULL,
    CONSTRAINT putaway_rule_pkey PRIMARY KEY (id),
    CONSTRAINT putaway_rule_ck1 CHECK (from_code <= to_code),
    CONSTRAINT putaway_rule_zone_id_warehouse_id_fkey FOREIGN KEY(zone_id, warehouse_id) REFERENCES stowmesh.zone (id, warehouse_id),
    CONSTRAINT putaway_rule_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id)
);

CREATE TABLE stowmesh.erp_item_ref (
    erp_system_id SMALLINT NOT NULL,
    owner_id SMALLINT NOT NULL,
    erp_code VARCHAR(64) NOT NULL,
    item_id BIGINT NOT NULL,
    CONSTRAINT erp_item_ref_pkey PRIMARY KEY (erp_system_id, erp_code, item_id),
    CONSTRAINT erp_item_ref_erp_system_id_owner_id_fkey FOREIGN KEY(erp_system_id, owner_id) REFERENCES stowmesh.erp_system (id, owner_id),
    CONSTRAINT erp_item_ref_item_id_owner_id_fkey FOREIGN KEY(item_id, owner_id) REFERENCES stowmesh.item (id, owner_id)
);

CREATE INDEX erp_item_ref_item ON stowmesh.erp_item_ref (item_id);

-- Z8: odtlačok príkazu a argumentov; Z38: final = false pri výsledku „čaká na preplánovanie“ (opakovanie krok vykoná)
-- Z57 (K11): krok patrí priestoru — zariadeniu (step_scope = device_id) alebo správam z ERP (step_scope = 0)
CREATE TABLE stowmesh.client_command (
    step_scope INTEGER NOT NULL,
    client_step_id UUID NOT NULL,
    device_id INTEGER NOT NULL,
    session_id BIGINT,
    command VARCHAR(40) NOT NULL,
    fingerprint CHAR(64) NOT NULL,
    final BOOLEAN DEFAULT true NOT NULL,
    client_time TIMESTAMP WITH TIME ZONE,
    received_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    result JSONB NOT NULL,
    CONSTRAINT client_command_pkey PRIMARY KEY (step_scope, client_step_id),
    CONSTRAINT client_command_scope_ck CHECK (step_scope = device_id OR step_scope = 0),
    CONSTRAINT client_command_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT client_command_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
);

CREATE INDEX client_command_age ON stowmesh.client_command (received_at);

CREATE TABLE stowmesh.status_history (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    entity VARCHAR(40) NOT NULL,
    entity_id BIGINT NOT NULL,
    sub_id BIGINT,
    from_status VARCHAR(20),
    to_status VARCHAR(20) NOT NULL,
    changed_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    user_id INTEGER,
    device_id INTEGER,
    session_id BIGINT,
    reason VARCHAR(500),
    CONSTRAINT status_history_pkey PRIMARY KEY (id),
    CONSTRAINT status_history_ck1 CHECK (to_status NOT IN ('cancelled', 'rejected') OR reason IS NOT NULL),
    CONSTRAINT status_history_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT status_history_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT status_history_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
);

CREATE INDEX status_history_entity ON stowmesh.status_history (entity, entity_id);

CREATE TABLE stowmesh.tag_print (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    first_no BIGINT NOT NULL,
    last_no BIGINT NOT NULL,
    printed_by INTEGER NOT NULL,
    device_id INTEGER,
    printed_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT tag_print_pkey PRIMARY KEY (id),
    CONSTRAINT tag_print_ck1 CHECK (first_no >= 1 AND first_no <= last_no AND last_no <= 999999999),
    CONSTRAINT tag_print_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT tag_print_printed_by_fkey FOREIGN KEY(printed_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT tag_print_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id)
);

CREATE INDEX tag_print_range ON stowmesh.tag_print (first_no, last_no);

CREATE TABLE stowmesh.inbound_order (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    erp_system_id SMALLINT NOT NULL,
    erp_doc_id VARCHAR(64) NOT NULL,
    erp_doc_no VARCHAR(40) NOT NULL,
    erp_version INTEGER DEFAULT '1' NOT NULL CONSTRAINT inbound_order_erp_version_check CHECK (erp_version >= 1),
    kind VARCHAR(20) NOT NULL CONSTRAINT inbound_order_kind_check CHECK (kind IN ('purchase', 'customer_return', 'transfer_in')),
    supplier_ref VARCHAR(100),
    expected_at TIMESTAMP WITH TIME ZONE,
    hold_on_receipt VARCHAR(20),
    origin VARCHAR(10) DEFAULT 'erp' NOT NULL CONSTRAINT inbound_order_origin_check CHECK (origin IN ('erp', 'wms')),
    orig_doc_no VARCHAR(40),
    status VARCHAR(20) DEFAULT 'expected' NOT NULL CONSTRAINT inbound_order_status_check CHECK (status IN ('expected', 'receiving', 'received', 'closed', 'cancelled')),
    cancel_reason VARCHAR(500),
    discrepancies_confirmed_by INTEGER,
    discrepancies_confirmed_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT inbound_order_pkey PRIMARY KEY (id),
    CONSTRAINT inbound_order_erp_system_id_erp_doc_id_key UNIQUE (erp_system_id, erp_doc_id),
    CONSTRAINT inbound_order_ck1 CHECK (((discrepancies_confirmed_by IS NULL) AND (discrepancies_confirmed_at IS NULL)) OR (NOT (discrepancies_confirmed_by IS NULL) AND NOT (discrepancies_confirmed_at IS NULL))),
    CONSTRAINT inbound_order_ck2 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    -- Z40: doklad založený v sklade je iba vratka od zákazníka
    CONSTRAINT inbound_order_ck3 CHECK (origin = 'erp' OR kind = 'customer_return'),
    CONSTRAINT inbound_order_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT inbound_order_erp_system_id_fkey FOREIGN KEY(erp_system_id) REFERENCES stowmesh.erp_system (id),
    CONSTRAINT inbound_order_hold_on_receipt_fkey FOREIGN KEY(hold_on_receipt) REFERENCES stowmesh.hold_code (code),
    CONSTRAINT inbound_order_discrepancies_confirmed_by_fkey FOREIGN KEY(discrepancies_confirmed_by) REFERENCES stowmesh.app_user (id)
);

CREATE INDEX inbound_order_doc_no ON stowmesh.inbound_order (erp_doc_no);

-- Z35: časť príjmu = jedna čiastočná príjemka do ERP; každá časť má vlastnú dávku na riadku
CREATE TABLE stowmesh.receipt_part (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    order_id BIGINT NOT NULL,
    part_no INTEGER NOT NULL CONSTRAINT receipt_part_part_no_check CHECK (part_no >= 1),
    status VARCHAR(20) DEFAULT 'open' NOT NULL CONSTRAINT receipt_part_status_check CHECK (status IN ('open', 'queued', 'confirmed', 'rejected')),
    send_no INTEGER DEFAULT '1' NOT NULL CONSTRAINT receipt_part_send_no_check CHECK (send_no >= 1),
    cancel_reason VARCHAR(500),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    queued_at TIMESTAMP WITH TIME ZONE,
    confirmed_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT receipt_part_pkey PRIMARY KEY (id),
    CONSTRAINT receipt_part_order_id_part_no_key UNIQUE (order_id, part_no),
    CONSTRAINT receipt_part_ck1 CHECK ((status = 'open') = (queued_at IS NULL)),
    CONSTRAINT receipt_part_ck2 CHECK ((status = 'confirmed') = (confirmed_at IS NOT NULL)),
    CONSTRAINT receipt_part_ck3 CHECK (NOT (status IN ('rejected')) OR cancel_reason IS NOT NULL),
    CONSTRAINT receipt_part_order_id_fkey FOREIGN KEY(order_id) REFERENCES stowmesh.inbound_order (id)
);

CREATE UNIQUE INDEX receipt_part_open ON stowmesh.receipt_part (order_id) WHERE status = 'open';

CREATE TABLE stowmesh.outbound_order (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    erp_system_id SMALLINT NOT NULL,
    erp_doc_id VARCHAR(64) NOT NULL,
    erp_doc_no VARCHAR(40) NOT NULL,
    erp_version INTEGER DEFAULT '1' NOT NULL CONSTRAINT outbound_order_erp_version_check CHECK (erp_version >= 1),
    kind VARCHAR(20) NOT NULL CONSTRAINT outbound_order_kind_check CHECK (kind IN ('sale', 'transfer_out', 'return_to_supplier')),
    customer_ref VARCHAR(100),
    ship_to JSONB,
    carrier_code VARCHAR(20),
    channel VARCHAR(40),
    attrs JSONB,
    priority SMALLINT DEFAULT '50' NOT NULL CONSTRAINT outbound_order_priority_check CHECK (priority BETWEEN 0 AND 100),
    due_at TIMESTAMP WITH TIME ZONE,
    wave_id BIGINT,
    shipment_id BIGINT,
    status VARCHAR(20) DEFAULT 'new' NOT NULL CONSTRAINT outbound_order_status_check CHECK (status IN ('new', 'allocated', 'short', 'released', 'picking', 'picked', 'packed', 'confirmed', 'shipped', 'cancel_pending', 'cancelled')),
    cancel_reason VARCHAR(500),
    picker_id INTEGER,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT outbound_order_pkey PRIMARY KEY (id),
    CONSTRAINT outbound_order_ship_to_json CHECK (jsonb_typeof(ship_to) = 'object'),
    CONSTRAINT outbound_order_attrs_json CHECK (jsonb_typeof(attrs) = 'object'),
    CONSTRAINT outbound_order_erp_system_id_erp_doc_id_key UNIQUE (erp_system_id, erp_doc_id),
    CONSTRAINT outbound_order_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT outbound_order_wave_id_warehouse_id_fkey FOREIGN KEY(wave_id, warehouse_id) REFERENCES stowmesh.wave (id, warehouse_id),
    CONSTRAINT outbound_order_shipment_id_warehouse_id_fkey FOREIGN KEY(shipment_id, warehouse_id) REFERENCES stowmesh.shipment (id, warehouse_id),
    CONSTRAINT outbound_order_ck1 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT outbound_order_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT outbound_order_erp_system_id_fkey FOREIGN KEY(erp_system_id) REFERENCES stowmesh.erp_system (id),
    CONSTRAINT outbound_order_picker_id_fkey FOREIGN KEY(picker_id) REFERENCES stowmesh.app_user (id)
);

CREATE INDEX outbound_order_wave ON stowmesh.outbound_order (wave_id) WHERE wave_id IS NOT NULL;

CREATE INDEX outbound_order_shipment ON stowmesh.outbound_order (shipment_id) WHERE shipment_id IS NOT NULL;

CREATE INDEX outbound_order_doc_no ON stowmesh.outbound_order (erp_doc_no);

CREATE INDEX outbound_order_live ON stowmesh.outbound_order (warehouse_id, status, priority DESC, due_at) WHERE status IN ('new', 'allocated', 'short', 'released', 'picking', 'picked', 'packed', 'confirmed', 'cancel_pending');

-- Z28: dnu aj potvrdenia ERP (ack/nack časti príjmu a dorovnania stavov)
CREATE TABLE stowmesh.inbox_message (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    erp_system_id SMALLINT NOT NULL,
    doc_kind VARCHAR(20) NOT NULL CONSTRAINT inbox_message_doc_kind_check CHECK (doc_kind IN ('item', 'inbound_order', 'outbound_order', 'receipt_part')),
    action VARCHAR(10) NOT NULL CONSTRAINT inbox_message_action_check CHECK (action IN ('upsert', 'cancel', 'ack', 'nack')),
    erp_doc_id VARCHAR(64) NOT NULL,
    erp_version INTEGER NOT NULL CONSTRAINT inbox_message_erp_version_check CHECK (erp_version >= 1),
    payload JSONB NOT NULL,
    status VARCHAR(20) DEFAULT 'received' NOT NULL CONSTRAINT inbox_message_status_check CHECK (status IN ('received', 'failed', 'applied', 'rejected', 'superseded')),
    line_results JSONB,
    attempts INTEGER DEFAULT '0' NOT NULL CONSTRAINT inbox_message_attempts_check CHECK (attempts >= 0),
    last_error VARCHAR(2000),
    received_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    processed_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT inbox_message_pkey PRIMARY KEY (id),
    CONSTRAINT inbox_message_erp_system_id_doc_kind_erp_doc_id_erp_version_key UNIQUE (erp_system_id, doc_kind, erp_doc_id, erp_version),
    CONSTRAINT inbox_message_erp_system_id_fkey FOREIGN KEY(erp_system_id) REFERENCES stowmesh.erp_system (id)
);

CREATE INDEX inbox_pending ON stowmesh.inbox_message (doc_kind, received_at) WHERE status IN ('received', 'failed');

-- Z28, Z34, Z35: katalóg správ von; stock.adjusted zaniká (Z6)
CREATE TABLE stowmesh.outbox_message (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    erp_system_id SMALLINT NOT NULL,
    message_type VARCHAR(40) NOT NULL CONSTRAINT outbox_message_message_type_check CHECK (message_type IN ('order.ack', 'order.nack', 'receipt.progress', 'receipt.closed', 'pick.confirmed', 'shipment.confirmed', 'order.cancel.result', 'order.version.rejected', 'stock.available', 'stock.snapshot', 'stock.issued')),
    aggregate_kind VARCHAR(20) NOT NULL CONSTRAINT outbox_message_aggregate_kind_check CHECK (aggregate_kind IN ('inbound_order', 'outbound_order', 'stock', 'stock_issue')),
    aggregate_id BIGINT NOT NULL,
    seq INTEGER NOT NULL CONSTRAINT outbox_message_seq_check CHECK (seq >= 1),
    payload JSONB NOT NULL,
    idempotency_key VARCHAR(100),
    status VARCHAR(20) DEFAULT 'pending' NOT NULL CONSTRAINT outbox_message_status_check CHECK (status IN ('pending', 'sent', 'acked', 'rejected', 'dead', 'resolved')),
    attempts INTEGER DEFAULT '0' NOT NULL CONSTRAINT outbox_message_attempts_check CHECK (attempts >= 0),
    lease_token VARCHAR(32),
    handed_at TIMESTAMP WITH TIME ZONE,
    next_attempt_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    last_error VARCHAR(2000),
    resolved_by INTEGER,
    resolved_note VARCHAR(500),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT outbox_message_pkey PRIMARY KEY (id),
    CONSTRAINT outbox_message_ck1 CHECK ((status = 'resolved') = (resolved_by IS NOT NULL) AND (status = 'resolved') = (resolved_note IS NOT NULL)),
    CONSTRAINT outbox_message_erp_system_id_aggregate_kind_aggregate_id_seq_ke UNIQUE (erp_system_id, aggregate_kind, aggregate_id, seq),
    CONSTRAINT outbox_message_erp_system_id_fkey FOREIGN KEY(erp_system_id) REFERENCES stowmesh.erp_system (id),
    CONSTRAINT outbox_message_resolved_by_fkey FOREIGN KEY(resolved_by) REFERENCES stowmesh.app_user (id)
);

CREATE INDEX outbox_due ON stowmesh.outbox_message (message_type, next_attempt_at) WHERE status IN ('pending', 'sent');

-- K6: opakované odoslanie má vlastný kľúč (číslo odoslania), ERP podľa neho deduplikuje
CREATE UNIQUE INDEX outbox_idempotency ON stowmesh.outbox_message (erp_system_id, idempotency_key) WHERE idempotency_key IS NOT NULL;

CREATE TABLE stowmesh.event_log (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    occurred_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    event_type VARCHAR(40) NOT NULL,
    user_id INTEGER,
    device_id INTEGER,
    session_id BIGINT,
    payload JSONB DEFAULT '{}' NOT NULL,
    CONSTRAINT event_log_pkey PRIMARY KEY (id, occurred_at),
    CONSTRAINT event_log_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT event_log_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT event_log_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
);

-- záznam ovládania aplikácie (obrazovky, skeny, ťuknutia, odpovede servera) — podklad na zlepšenie obrazoviek;
-- (device_id, run_id, seq) = poradie v jednom behu aplikácie, opakované odoslanie dávky sa zapíše raz
CREATE TABLE stowmesh.ui_event (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    device_id INTEGER NOT NULL,
    user_id INTEGER,
    session_id BIGINT,
    run_id VARCHAR(32) NOT NULL,
    seq INTEGER NOT NULL CONSTRAINT ui_event_seq_check CHECK (seq >= 0),
    occurred_at TIMESTAMP WITH TIME ZONE NOT NULL,
    received_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    clock_skew_ms BIGINT NOT NULL,
    screen VARCHAR(60),
    kind VARCHAR(20) NOT NULL CONSTRAINT ui_event_kind_check CHECK (kind IN ('app', 'screen', 'back', 'tap', 'scan', 'api', 'error', 'msg')),
    payload JSONB DEFAULT '{}' NOT NULL,
    CONSTRAINT ui_event_pkey PRIMARY KEY (id),
    CONSTRAINT ui_event_device_id_run_id_seq_key UNIQUE (device_id, run_id, seq),
    CONSTRAINT ui_event_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT ui_event_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT ui_event_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
);

CREATE INDEX ui_event_time ON stowmesh.ui_event (occurred_at);

CREATE INDEX ui_event_user ON stowmesh.ui_event (user_id, occurred_at) WHERE user_id IS NOT NULL;

CREATE TABLE stowmesh.inbound_line (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    order_id BIGINT NOT NULL,
    line_no INTEGER NOT NULL CONSTRAINT inbound_line_line_no_check CHECK (line_no > 0),
    erp_line_id VARCHAR(64),
    erp_item_code VARCHAR(64) NOT NULL,
    item_id BIGINT,
    qty_expected NUMERIC(12, 3) NOT NULL CONSTRAINT inbound_line_qty_expected_check CHECK (qty_expected >= 0 AND qty_expected <= 1000000),
    qty_received NUMERIC(12, 3) DEFAULT '0' NOT NULL CONSTRAINT inbound_line_qty_received_check CHECK (qty_received >= 0 AND qty_received <= 1000000),
    status VARCHAR(20) DEFAULT 'open' NOT NULL CONSTRAINT inbound_line_status_check CHECK (status IN ('open', 'partial', 'complete', 'error', 'cancelled')),
    error_text VARCHAR(1000),
    cancel_reason VARCHAR(500),
    return_reason VARCHAR(20),
    return_condition VARCHAR(20) CONSTRAINT inbound_line_return_condition_check CHECK (return_condition IN ('sellable', 'damaged')),
    CONSTRAINT inbound_line_pkey PRIMARY KEY (id),
    CONSTRAINT inbound_line_order_id_line_no_key UNIQUE (order_id, line_no),
    CONSTRAINT inbound_line_id_item_id_key UNIQUE (id, item_id),
    CONSTRAINT inbound_line_ck1 CHECK (item_id IS NOT NULL OR status IN ('error', 'cancelled')),
    CONSTRAINT inbound_line_ck2 CHECK (status <> 'error' OR error_text IS NOT NULL),
    CONSTRAINT inbound_line_ck3 CHECK (erp_line_id IS NOT NULL OR qty_expected = 0),
    CONSTRAINT inbound_line_ck4 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT inbound_line_order_id_fkey FOREIGN KEY(order_id) REFERENCES stowmesh.inbound_order (id),
    CONSTRAINT inbound_line_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT inbound_line_return_reason_fkey FOREIGN KEY(return_reason) REFERENCES stowmesh.return_reason (code)
);

CREATE UNIQUE INDEX inbound_line_erp_line ON stowmesh.inbound_line (order_id, erp_line_id) WHERE erp_line_id IS NOT NULL;

-- Z36: qty_short = nedodané (po prevzatí výdajky definitívne), nie súčet rezervácií
CREATE TABLE stowmesh.outbound_line (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    order_id BIGINT NOT NULL,
    line_no INTEGER NOT NULL CONSTRAINT outbound_line_line_no_check CHECK (line_no > 0),
    erp_line_id VARCHAR(64) NOT NULL,
    erp_item_code VARCHAR(64) NOT NULL,
    item_id BIGINT,
    qty_ordered NUMERIC(12, 3) NOT NULL CONSTRAINT outbound_line_qty_ordered_check CHECK (qty_ordered > 0 AND qty_ordered <= 1000000),
    qty_allocated NUMERIC(12, 3) DEFAULT '0' NOT NULL CONSTRAINT outbound_line_qty_allocated_check CHECK (qty_allocated >= 0 AND qty_allocated <= 1000000),
    qty_picked NUMERIC(12, 3) DEFAULT '0' NOT NULL CONSTRAINT outbound_line_qty_picked_check CHECK (qty_picked >= 0 AND qty_picked <= 1000000),
    qty_short NUMERIC(12, 3) DEFAULT '0' NOT NULL CONSTRAINT outbound_line_qty_short_check CHECK (qty_short >= 0 AND qty_short <= 1000000),
    status VARCHAR(20) DEFAULT 'open' NOT NULL CONSTRAINT outbound_line_status_check CHECK (status IN ('open', 'allocated', 'short', 'picked', 'error', 'cancelled')),
    error_text VARCHAR(1000),
    cancel_reason VARCHAR(500),
    CONSTRAINT outbound_line_pkey PRIMARY KEY (id),
    CONSTRAINT outbound_line_order_id_line_no_key UNIQUE (order_id, line_no),
    CONSTRAINT outbound_line_order_id_erp_line_id_key UNIQUE (order_id, erp_line_id),
    CONSTRAINT outbound_line_id_item_id_key UNIQUE (id, item_id),
    CONSTRAINT outbound_line_ck1 CHECK (item_id IS NOT NULL OR status IN ('error', 'cancelled')),
    CONSTRAINT outbound_line_ck2 CHECK (status <> 'error' OR error_text IS NOT NULL),
    CONSTRAINT outbound_line_ck3 CHECK (qty_allocated + qty_picked + qty_short <= qty_ordered),
    CONSTRAINT outbound_line_ck4 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT outbound_line_order_id_fkey FOREIGN KEY(order_id) REFERENCES stowmesh.outbound_order (id),
    CONSTRAINT outbound_line_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT outbound_line_id_order_id_key UNIQUE (id, order_id)
);

CREATE INDEX outbound_line_item ON stowmesh.outbound_line (item_id) WHERE status IN ('open', 'short');

CREATE TABLE stowmesh.parcel (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    sscc CHAR(18) NOT NULL,
    outbound_order_id BIGINT,
    shipment_id BIGINT,
    parcel_type_code VARCHAR(20),
    status VARCHAR(20) DEFAULT 'open' NOT NULL CONSTRAINT parcel_status_check CHECK (status IN ('open', 'closed', 'shipped', 'cancelled')),
    cancel_reason VARCHAR(500),
    tracking_no VARCHAR(64),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    closed_at TIMESTAMP WITH TIME ZONE,
    shipped_at TIMESTAMP WITH TIME ZONE,
    cancelled_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT parcel_pkey PRIMARY KEY (id),
    CONSTRAINT parcel_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT parcel_outbound_order_id_warehouse_id_fkey FOREIGN KEY(outbound_order_id, warehouse_id) REFERENCES stowmesh.outbound_order (id, warehouse_id),
    CONSTRAINT parcel_shipment_id_warehouse_id_fkey FOREIGN KEY(shipment_id, warehouse_id) REFERENCES stowmesh.shipment (id, warehouse_id),
    CONSTRAINT parcel_ck6 CHECK ((CASE WHEN outbound_order_id IS NULL THEN 0 ELSE 1 END + CASE WHEN shipment_id IS NULL THEN 0 ELSE 1 END) = 1),
    CONSTRAINT parcel_ck1 CHECK (sscc ~ '^[0-9]{18}$'),
    CONSTRAINT parcel_ck2 CHECK (((closed_at IS NOT NULL) AND (status IN ('closed', 'shipped'))) OR (NOT (closed_at IS NOT NULL) AND NOT (status IN ('closed', 'shipped')))),
    CONSTRAINT parcel_ck3 CHECK (((shipped_at IS NOT NULL) AND (status = 'shipped')) OR (NOT (shipped_at IS NOT NULL) AND NOT (status = 'shipped'))),
    CONSTRAINT parcel_ck4 CHECK (((cancelled_at IS NOT NULL) AND (status = 'cancelled')) OR (NOT (cancelled_at IS NOT NULL) AND NOT (status = 'cancelled'))),
    CONSTRAINT parcel_ck5 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT parcel_sscc_key UNIQUE (sscc),
    CONSTRAINT parcel_parcel_type_code_fkey FOREIGN KEY(parcel_type_code) REFERENCES stowmesh.parcel_type (code)
);

CREATE INDEX parcel_order ON stowmesh.parcel (outbound_order_id);

CREATE INDEX parcel_shipment ON stowmesh.parcel (shipment_id) WHERE shipment_id IS NOT NULL;

-- Z35: dávka = riadok príjmu × časť príjmu; rezervuje sa až po potvrdení ERP (erp_confirmed_at).
-- Dávka bez časti (počiatočný stav Z26, prebytok inventúry) potvrdenie nepotrebuje.
CREATE TABLE stowmesh.lot (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    item_id BIGINT NOT NULL,
    inbound_line_id BIGINT,
    receipt_part_id BIGINT,
    erp_confirmed_at TIMESTAMP WITH TIME ZONE,
    received_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    fifo_date DATE DEFAULT CURRENT_DATE NOT NULL,
    best_before DATE,
    attrs JSONB DEFAULT '{}' NOT NULL,
    damaged BOOLEAN DEFAULT false NOT NULL,
    CONSTRAINT lot_pkey PRIMARY KEY (id),
    CONSTRAINT lot_attrs_json CHECK (jsonb_typeof(attrs) = 'object'),
    CONSTRAINT lot_id_item_id_key UNIQUE (id, item_id),
    CONSTRAINT lot_ck1 CHECK (receipt_part_id IS NULL OR inbound_line_id IS NOT NULL),
    CONSTRAINT lot_ck2 CHECK (erp_confirmed_at IS NULL OR receipt_part_id IS NOT NULL),
    CONSTRAINT lot_inbound_line_id_item_id_fkey FOREIGN KEY(inbound_line_id, item_id) REFERENCES stowmesh.inbound_line (id, item_id),
    CONSTRAINT lot_receipt_part_id_fkey FOREIGN KEY(receipt_part_id) REFERENCES stowmesh.receipt_part (id),
    CONSTRAINT lot_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id)
);

CREATE INDEX lot_inbound_line ON stowmesh.lot (inbound_line_id) WHERE inbound_line_id IS NOT NULL;

-- receipt_part_id prvý: potvrdenie časti príjmu (UPDATE lot ... WHERE receipt_part_id) by inak prechádzalo celú tabuľku
CREATE UNIQUE INDEX lot_part ON stowmesh.lot (receipt_part_id, inbound_line_id, best_before, damaged) NULLS NOT DISTINCT WHERE receipt_part_id IS NOT NULL;

-- docs/behaviour.md 3.5: pravidlá vychystávania. Zmena = nová sada (rule_set) celá naraz; stará dostane valid_to.
-- Riadky sa nemenia, jazda si pamätá pravidlo, s ktorým vznikla.
CREATE TABLE stowmesh.pick_rule (
    id INTEGER GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    rule_set INTEGER NOT NULL CONSTRAINT pick_rule_rule_set_check CHECK (rule_set >= 1),
    seq SMALLINT NOT NULL CONSTRAINT pick_rule_seq_check CHECK (seq >= 1),
    name VARCHAR(100) NOT NULL,
    conditions JSONB DEFAULT '{}' NOT NULL,
    method VARCHAR(20) NOT NULL CONSTRAINT pick_rule_method_check CHECK (method IN ('discrete', 'cluster', 'batch')),
    params JSONB DEFAULT '{}' NOT NULL,
    valid_from TIMESTAMP WITH TIME ZONE NOT NULL,
    valid_to TIMESTAMP WITH TIME ZONE,
    reason VARCHAR(500) NOT NULL,
    created_by INTEGER,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pick_rule_pkey PRIMARY KEY (id),
    CONSTRAINT pick_rule_conditions_json CHECK (jsonb_typeof(conditions) = 'object'),
    CONSTRAINT pick_rule_params_json CHECK (jsonb_typeof(params) = 'object'),
    CONSTRAINT pick_rule_warehouse_id_rule_set_seq_key UNIQUE (warehouse_id, rule_set, seq),
    CONSTRAINT pick_rule_ck1 CHECK (valid_to IS NULL OR valid_to >= valid_from),
    CONSTRAINT pick_rule_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT pick_rule_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
);

-- docs/behaviour.md 3.5: jazda = práca jedného skladníka (úlohy v poradí trasy). after_run_id: postupné delenie po celkoch —
-- jazda sa dá vziať, až keď je predchádzajúca časť hotová.
CREATE TABLE stowmesh.pick_run (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    wave_id BIGINT NOT NULL,
    rule_id INTEGER,
    method VARCHAR(20) NOT NULL CONSTRAINT pick_run_method_check CHECK (method IN ('discrete', 'cluster', 'batch')),
    zone_id INTEGER,
    space_id INTEGER,
    part_no SMALLINT CONSTRAINT pick_run_part_no_check CHECK (part_no >= 1),
    after_run_id BIGINT,
    status VARCHAR(20) DEFAULT 'open' NOT NULL CONSTRAINT pick_run_status_check CHECK (status IN ('open', 'assigned', 'in_progress', 'done', 'cancelled')),
    cancel_reason VARCHAR(500),
    assigned_to INTEGER,
    travel_mode VARCHAR(100),
    slots SMALLINT CONSTRAINT pick_run_slots_check CHECK (slots >= 1),
    cart_type_code VARCHAR(20),
    cart_location_id BIGINT,
    sort_location_id BIGINT,
    merge_location_id BIGINT,
    priority SMALLINT DEFAULT '50' NOT NULL CONSTRAINT pick_run_priority_check CHECK (priority BETWEEN 0 AND 100),
    due_at TIMESTAMP WITH TIME ZONE,
    planned_m NUMERIC(12, 1),
    planned_s NUMERIC(12, 1),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    started_at TIMESTAMP WITH TIME ZONE,
    last_seen_at TIMESTAMP WITH TIME ZONE,
    cart_dropped_at TIMESTAMP WITH TIME ZONE,
    done_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pick_run_pkey PRIMARY KEY (id),
    CONSTRAINT pick_run_wave_id_warehouse_id_fkey FOREIGN KEY(wave_id, warehouse_id) REFERENCES stowmesh.wave (id, warehouse_id),
    CONSTRAINT pick_run_rule_id_fkey FOREIGN KEY(rule_id) REFERENCES stowmesh.pick_rule (id),
    CONSTRAINT pick_run_zone_id_warehouse_id_fkey FOREIGN KEY(zone_id, warehouse_id) REFERENCES stowmesh.zone (id, warehouse_id),
    CONSTRAINT pick_run_after_run_id_fkey FOREIGN KEY(after_run_id) REFERENCES stowmesh.pick_run (id),
    CONSTRAINT pick_run_assigned_to_fkey FOREIGN KEY(assigned_to) REFERENCES stowmesh.app_user (id),
    CONSTRAINT pick_run_space_id_warehouse_id_fkey FOREIGN KEY(space_id, warehouse_id) REFERENCES stowmesh.space (id, warehouse_id),
    CONSTRAINT pick_run_cart_type_code_fkey FOREIGN KEY(cart_type_code) REFERENCES stowmesh.cart_type (code),
    CONSTRAINT pick_run_cart_location_id_warehouse_id_fkey FOREIGN KEY(cart_location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT pick_run_sort_location_id_warehouse_id_fkey FOREIGN KEY(sort_location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT pick_run_merge_location_id_warehouse_id_fkey FOREIGN KEY(merge_location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT pick_run_ck1 CHECK (((status IN ('done', 'cancelled')) AND (done_at IS NOT NULL)) OR (NOT (status IN ('done', 'cancelled')) AND NOT (done_at IS NOT NULL))),
    CONSTRAINT pick_run_ck2 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT pick_run_ck3 CHECK (NOT (status IN ('assigned', 'in_progress')) OR assigned_to IS NOT NULL)
);

CREATE INDEX pick_run_wave ON stowmesh.pick_run (wave_id);

CREATE INDEX pick_run_live ON stowmesh.pick_run (warehouse_id, status, priority DESC) WHERE status IN ('open', 'assigned', 'in_progress');

CREATE INDEX pick_run_assigned ON stowmesh.pick_run (assigned_to) WHERE status IN ('assigned', 'in_progress');

-- docs/behaviour.md 3.5: kde smie skladník brať jazdy (bez riadku = všade)
CREATE TABLE stowmesh.work_scope (
    id INTEGER GENERATED ALWAYS AS IDENTITY (START WITH 1),
    user_id INTEGER NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    zone_id INTEGER,
    space_id INTEGER,
    CONSTRAINT work_scope_pkey PRIMARY KEY (id),
    CONSTRAINT work_scope_ck1 CHECK (zone_id IS NOT NULL OR space_id IS NOT NULL),
    CONSTRAINT work_scope_space_id_warehouse_id_fkey FOREIGN KEY(space_id, warehouse_id) REFERENCES stowmesh.space (id, warehouse_id),
    CONSTRAINT work_scope_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id) ON DELETE CASCADE,
    CONSTRAINT work_scope_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT work_scope_zone_id_warehouse_id_fkey FOREIGN KEY(zone_id, warehouse_id) REFERENCES stowmesh.zone (id, warehouse_id)
);

CREATE INDEX work_scope_user ON stowmesh.work_scope (user_id, warehouse_id);

-- Z10: presun bez povinného dôvodu
CREATE TABLE stowmesh.task (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    kind VARCHAR(20) NOT NULL CONSTRAINT task_kind_check CHECK (kind IN ('pick', 'putaway', 'move', 'replenish', 'count', 'return')),
    status VARCHAR(20) DEFAULT 'open' NOT NULL CONSTRAINT task_status_check CHECK (status IN ('open', 'assigned', 'in_progress', 'done', 'cancelled')),
    cancel_reason VARCHAR(500),
    priority SMALLINT DEFAULT '50' NOT NULL,
    reason VARCHAR(500),
    item_id BIGINT,
    from_location_id BIGINT,
    from_parcel_id BIGINT,
    to_location_id BIGINT,
    qty NUMERIC(12, 3) CONSTRAINT task_qty_check CHECK (qty >= 0 AND qty <= 1000000),
    qty_done NUMERIC(12, 3) DEFAULT '0' NOT NULL CONSTRAINT task_qty_done_check CHECK (qty_done >= 0 AND qty_done <= 1000000),
    outbound_order_id BIGINT,
    outbound_line_id BIGINT,
    inbound_line_id BIGINT,
    count_id BIGINT,
    assigned_to INTEGER,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    done_at TIMESTAMP WITH TIME ZONE,
    later_at TIMESTAMP WITH TIME ZONE,
    pick_run_id BIGINT,
    stop_seq INTEGER,
    slot_no SMALLINT CONSTRAINT task_slot_no_check CHECK (slot_no >= 1),
    CONSTRAINT task_pkey PRIMARY KEY (id),
    CONSTRAINT task_ck1 CHECK (kind <> 'count' OR count_id IS NOT NULL),
    CONSTRAINT task_ck2 CHECK (kind <> 'return' OR (from_parcel_id IS NOT NULL AND outbound_order_id IS NOT NULL)),
    CONSTRAINT task_ck4 CHECK (qty IS NULL OR qty_done <= qty),
    CONSTRAINT task_ck5 CHECK (((status IN ('done', 'cancelled')) AND (done_at IS NOT NULL)) OR (NOT (status IN ('done', 'cancelled')) AND NOT (done_at IS NOT NULL))),
    CONSTRAINT task_ck6 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT task_ck7 CHECK (kind <> 'pick' OR (outbound_line_id IS NOT NULL AND outbound_order_id IS NOT NULL AND item_id IS NOT NULL)),
    CONSTRAINT task_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT task_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT task_from_location_id_fkey FOREIGN KEY(from_location_id) REFERENCES stowmesh.location (id),
    CONSTRAINT task_from_parcel_id_fkey FOREIGN KEY(from_parcel_id) REFERENCES stowmesh.parcel (id),
    CONSTRAINT task_to_location_id_fkey FOREIGN KEY(to_location_id) REFERENCES stowmesh.location (id),
    CONSTRAINT task_outbound_order_id_fkey FOREIGN KEY(outbound_order_id) REFERENCES stowmesh.outbound_order (id),
    CONSTRAINT task_outbound_line_id_outbound_order_id_fkey FOREIGN KEY(outbound_line_id, outbound_order_id) REFERENCES stowmesh.outbound_line (id, order_id),
    CONSTRAINT task_inbound_line_id_fkey FOREIGN KEY(inbound_line_id) REFERENCES stowmesh.inbound_line (id),
    CONSTRAINT task_assigned_to_fkey FOREIGN KEY(assigned_to) REFERENCES stowmesh.app_user (id),
    CONSTRAINT task_pick_run_id_fkey FOREIGN KEY(pick_run_id) REFERENCES stowmesh.pick_run (id),
    CONSTRAINT task_ck8 CHECK (pick_run_id IS NULL OR kind = 'pick')
);

CREATE INDEX task_run ON stowmesh.task (pick_run_id) WHERE pick_run_id IS NOT NULL;

CREATE INDEX task_assigned ON stowmesh.task (assigned_to) WHERE status IN ('assigned', 'in_progress');

CREATE INDEX task_open ON stowmesh.task (warehouse_id, kind, priority DESC) WHERE status IN ('open', 'assigned', 'in_progress');

-- úloha vychystania = práca na riadku výdajky (Z39): najviac jedna živá na riadok
CREATE UNIQUE INDEX task_pick_line ON stowmesh.task (outbound_line_id) WHERE kind = 'pick' AND status IN ('open', 'assigned', 'in_progress');

-- Z33: move_seq zvýši každá zmena qty (rezervácia nie) — Σ move_seq riadkov (lokácia, artikel) = verzia obsahu.
-- Z31/E12: v nálepke iba jej artikel (tag_item_id + zložený FK na location).
-- docs/behaviour.md 3.5: v spoločnom balíku zásielky (parcel.shipment_id) nesie riadok zásoby výdajku (outbound_order_id).
CREATE TABLE stowmesh.stock (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    item_id BIGINT NOT NULL,
    lot_id BIGINT NOT NULL,
    location_id BIGINT,
    parcel_id BIGINT,
    outbound_order_id BIGINT,
    tag_item_id BIGINT,
    hold_code VARCHAR(20),
    held_at TIMESTAMP WITH TIME ZONE,
    held_by INTEGER,
    qty NUMERIC(12, 3) NOT NULL CONSTRAINT stock_qty_check CHECK (qty >= 0 AND qty <= 1000000),
    allocated_qty NUMERIC(12, 3) DEFAULT '0' NOT NULL CONSTRAINT stock_allocated_qty_check CHECK (allocated_qty >= 0 AND allocated_qty <= 1000000),
    move_seq BIGINT DEFAULT '1' NOT NULL,
    version INTEGER DEFAULT '1' NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT stock_pkey PRIMARY KEY (id),
    CONSTRAINT stock_id_item_id_key UNIQUE (id, item_id),
    CONSTRAINT stock_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT stock_id_lot_id_key UNIQUE (id, lot_id),
    CONSTRAINT stock_lot_id_item_id_fkey FOREIGN KEY(lot_id, item_id) REFERENCES stowmesh.lot (id, item_id),
    CONSTRAINT stock_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT stock_location_id_tag_item_id_fkey FOREIGN KEY(location_id, tag_item_id) REFERENCES stowmesh.location (id, tag_item_id),
    CONSTRAINT stock_parcel_id_warehouse_id_fkey FOREIGN KEY(parcel_id, warehouse_id) REFERENCES stowmesh.parcel (id, warehouse_id),
    CONSTRAINT stock_ck1 CHECK ((CASE WHEN location_id IS NULL THEN 0 ELSE 1 END + CASE WHEN parcel_id IS NULL THEN 0 ELSE 1 END) = 1),
    CONSTRAINT stock_ck2 CHECK (allocated_qty <= qty),
    CONSTRAINT stock_ck3 CHECK (allocated_qty = 0 OR hold_code IS NULL),
    CONSTRAINT stock_ck4 CHECK (allocated_qty = 0 OR location_id IS NOT NULL),
    CONSTRAINT stock_ck5 CHECK (((hold_code IS NULL) AND (held_at IS NULL)) OR (NOT (hold_code IS NULL) AND NOT (held_at IS NULL))),
    CONSTRAINT stock_ck6 CHECK (tag_item_id IS NULL OR tag_item_id = item_id),
    CONSTRAINT stock_ck7 CHECK (outbound_order_id IS NULL OR parcel_id IS NOT NULL),
    CONSTRAINT stock_outbound_order_id_warehouse_id_fkey FOREIGN KEY(outbound_order_id, warehouse_id) REFERENCES stowmesh.outbound_order (id, warehouse_id),
    CONSTRAINT stock_place_key UNIQUE NULLS NOT DISTINCT (location_id, parcel_id, lot_id, hold_code, outbound_order_id),
    CONSTRAINT stock_hold_code_fkey FOREIGN KEY(hold_code) REFERENCES stowmesh.hold_code (code),
    CONSTRAINT stock_held_by_fkey FOREIGN KEY(held_by) REFERENCES stowmesh.app_user (id)
);

CREATE INDEX stock_item ON stowmesh.stock (item_id) WHERE qty > 0;

CREATE INDEX stock_parcel ON stowmesh.stock (parcel_id) WHERE parcel_id IS NOT NULL;

-- snímka (lokácia, artikel) pri zadaní inventúry a pri ukončení (Z3, Z33)
CREATE INDEX stock_location_item ON stowmesh.stock (location_id, item_id) WHERE location_id IS NOT NULL;

CREATE TABLE stowmesh.allocation (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    outbound_line_id BIGINT NOT NULL,
    order_id BIGINT NOT NULL,
    stock_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    task_id BIGINT,
    qty NUMERIC(12, 3) NOT NULL CONSTRAINT allocation_qty_check CHECK (qty > 0 AND qty <= 1000000),
    picked_qty NUMERIC(12, 3) DEFAULT '0' NOT NULL CONSTRAINT allocation_picked_qty_check CHECK (picked_qty >= 0 AND picked_qty <= 1000000),
    short_qty NUMERIC(12, 3) DEFAULT '0' NOT NULL CONSTRAINT allocation_short_qty_check CHECK (short_qty >= 0 AND short_qty <= 1000000),
    status VARCHAR(20) DEFAULT 'open' NOT NULL CONSTRAINT allocation_status_check CHECK (status IN ('open', 'done', 'cancelled')),
    cancel_reason VARCHAR(500),
    expires_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_by INTEGER,
    CONSTRAINT allocation_pkey PRIMARY KEY (id),
    CONSTRAINT allocation_outbound_line_id_item_id_fkey FOREIGN KEY(outbound_line_id, item_id) REFERENCES stowmesh.outbound_line (id, item_id),
    CONSTRAINT allocation_outbound_line_id_order_id_fkey FOREIGN KEY(outbound_line_id, order_id) REFERENCES stowmesh.outbound_line (id, order_id),
    CONSTRAINT allocation_order_id_warehouse_id_fkey FOREIGN KEY(order_id, warehouse_id) REFERENCES stowmesh.outbound_order (id, warehouse_id),
    CONSTRAINT allocation_stock_id_item_id_fkey FOREIGN KEY(stock_id, item_id) REFERENCES stowmesh.stock (id, item_id),
    CONSTRAINT allocation_stock_id_warehouse_id_fkey FOREIGN KEY(stock_id, warehouse_id) REFERENCES stowmesh.stock (id, warehouse_id),
    CONSTRAINT allocation_ck1 CHECK (picked_qty + short_qty <= qty),
    CONSTRAINT allocation_ck2 CHECK (status <> 'done' OR picked_qty + short_qty = qty),
    CONSTRAINT allocation_ck3 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT allocation_task_id_fkey FOREIGN KEY(task_id) REFERENCES stowmesh.task (id),
    CONSTRAINT allocation_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
);

CREATE INDEX allocation_age ON stowmesh.allocation (created_at) WHERE status = 'open';

CREATE INDEX allocation_task ON stowmesh.allocation (task_id) WHERE task_id IS NOT NULL;

CREATE INDEX allocation_line ON stowmesh.allocation (outbound_line_id);

CREATE INDEX allocation_stock ON stowmesh.allocation (stock_id);

-- Z1: bez schvaľovania (planned → counting → closed)
CREATE TABLE stowmesh.count_doc (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    kind VARCHAR(20) NOT NULL CONSTRAINT count_doc_kind_check CHECK (kind IN ('cyclic', 'adhoc', 'short_pick', 'recount', 'pick_count')),
    status VARCHAR(20) DEFAULT 'planned' NOT NULL CONSTRAINT count_doc_status_check CHECK (status IN ('planned', 'counting', 'closed', 'cancelled')),
    cancel_reason VARCHAR(500),
    source_allocation_id BIGINT,
    planned_for DATE,
    created_by INTEGER,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    closed_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT count_doc_pkey PRIMARY KEY (id),
    CONSTRAINT count_doc_id_warehouse_id_key UNIQUE (id, warehouse_id),
    CONSTRAINT count_doc_ck1 CHECK (kind <> 'short_pick' OR source_allocation_id IS NOT NULL),
    CONSTRAINT count_doc_ck2 CHECK ((status = 'closed') = (closed_at IS NOT NULL)),
    CONSTRAINT count_doc_ck3 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT count_doc_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT count_doc_source_allocation_id_fkey FOREIGN KEY(source_allocation_id) REFERENCES stowmesh.allocation (id),
    CONSTRAINT count_doc_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
);

-- Kolo počítania lokácie (Z4: každé kolo vlastná identita). Z7: lokácia vlastného skladu.
-- Z19: rozsah celá lokácia / jeden artikel. Z32: nálepka v kole = riadok s parent_id na kolo rodiča.
-- Z2: lokácia (aj nálepka) má naraz najviac jedno kolo v stave counting.
CREATE TABLE stowmesh.count_location (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    count_id BIGINT NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    location_id BIGINT NOT NULL,
    location_kind VARCHAR(20) NOT NULL,
    parent_id BIGINT,
    scope VARCHAR(10) DEFAULT 'full' NOT NULL CONSTRAINT count_location_scope_check CHECK (scope IN ('full', 'item')),
    item_id BIGINT,
    status VARCHAR(20) DEFAULT 'pending' NOT NULL CONSTRAINT count_location_status_check CHECK (status IN ('pending', 'counting', 'done', 'incomplete', 'cancelled')),
    cancel_reason VARCHAR(500),
    started_at TIMESTAMP WITH TIME ZONE,
    counted_by INTEGER,
    done_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT count_location_pkey PRIMARY KEY (id),
    CONSTRAINT count_location_ck1 CHECK ((status IN ('done', 'incomplete')) = (done_at IS NOT NULL)),
    CONSTRAINT count_location_ck2 CHECK ((scope = 'item') = (item_id IS NOT NULL)),
    CONSTRAINT count_location_ck3 CHECK ((location_kind = 'tag') = (parent_id IS NOT NULL)),
    CONSTRAINT count_location_ck4 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT count_location_ck5 CHECK (status IN ('pending', 'cancelled') OR started_at IS NOT NULL),
    CONSTRAINT count_location_count_id_warehouse_id_fkey FOREIGN KEY(count_id, warehouse_id) REFERENCES stowmesh.count_doc (id, warehouse_id),
    CONSTRAINT count_location_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT count_location_location_id_location_kind_fkey FOREIGN KEY(location_id, location_kind) REFERENCES stowmesh.location (id, kind),
    CONSTRAINT count_location_parent_id_fkey FOREIGN KEY(parent_id) REFERENCES stowmesh.count_location (id),
    CONSTRAINT count_location_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT count_location_counted_by_fkey FOREIGN KEY(counted_by) REFERENCES stowmesh.app_user (id)
);

CREATE UNIQUE INDEX count_location_active ON stowmesh.count_location (location_id) WHERE status = 'counting';

CREATE INDEX count_location_coverage ON stowmesh.count_location (location_id, done_at DESC) WHERE status = 'done';

CREATE INDEX count_location_doc ON stowmesh.count_location (count_id);

CREATE INDEX count_location_parent ON stowmesh.count_location (parent_id) WHERE parent_id IS NOT NULL;

-- Z18, Z20, Z33: aktuálny súčet artikla v kole; snímka (množstvo aj verzia obsahu) posledného zadania
CREATE TABLE stowmesh.count_entry (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    count_location_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    qty_counted NUMERIC(15, 3) DEFAULT '0' NOT NULL CONSTRAINT count_entry_qty_counted_check CHECK (qty_counted >= 0),
    entries INTEGER DEFAULT '0' NOT NULL CONSTRAINT count_entry_entries_check CHECK (entries >= 0),
    edits INTEGER DEFAULT '0' NOT NULL CONSTRAINT count_entry_edits_check CHECK (edits >= 0),
    expected_qty NUMERIC(15, 3),
    expected_ver BIGINT,
    first_ver BIGINT,
    needs_recount BOOLEAN DEFAULT false NOT NULL,
    entered_by INTEGER,
    entered_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT count_entry_pkey PRIMARY KEY (id),
    CONSTRAINT count_entry_count_location_id_item_id_key UNIQUE (count_location_id, item_id),
    CONSTRAINT count_entry_ck1 CHECK (entries = 0 OR (expected_qty IS NOT NULL AND expected_ver IS NOT NULL AND first_ver IS NOT NULL AND entered_by IS NOT NULL)),
    CONSTRAINT count_entry_count_location_id_fkey FOREIGN KEY(count_location_id) REFERENCES stowmesh.count_location (id),
    CONSTRAINT count_entry_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT count_entry_entered_by_fkey FOREIGN KEY(entered_by) REFERENCES stowmesh.app_user (id)
);

-- Z18: každé zadanie (nemenné)
CREATE TABLE stowmesh.count_entry_log (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    count_entry_id BIGINT NOT NULL,
    mode VARCHAR(10) NOT NULL CONSTRAINT count_entry_log_mode_check CHECK (mode IN ('add', 'set', 'recount')),
    qty NUMERIC(15, 3) NOT NULL CONSTRAINT count_entry_log_qty_check CHECK (qty >= 0),
    from_qty NUMERIC(15, 3) NOT NULL,
    to_qty NUMERIC(15, 3) NOT NULL,
    expected_qty NUMERIC(15, 3) NOT NULL,
    expected_ver BIGINT NOT NULL,
    moved_between BOOLEAN DEFAULT false NOT NULL,
    user_id INTEGER NOT NULL,
    device_id INTEGER,
    session_id BIGINT,
    client_step_id UUID,
    entered_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT count_entry_log_pkey PRIMARY KEY (id),
    CONSTRAINT count_entry_log_count_entry_id_fkey FOREIGN KEY(count_entry_id) REFERENCES stowmesh.count_entry (id),
    CONSTRAINT count_entry_log_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT count_entry_log_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT count_entry_log_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
);

CREATE INDEX count_entry_log_entry ON stowmesh.count_entry_log (count_entry_id);

-- Z5, Z34: nemenný záznam rozdielu (report); do ERP sa neposiela (porovnanie zásob s ERP robí nástroj mimo WMS, Z61)
CREATE TABLE stowmesh.stock_difference (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    count_location_id BIGINT NOT NULL,
    location_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    expected_qty NUMERIC(15, 3) NOT NULL,
    counted_qty NUMERIC(15, 3) NOT NULL,
    delta NUMERIC(15, 3) NOT NULL CONSTRAINT stock_difference_delta_check CHECK (delta <> 0),
    edited BOOLEAN DEFAULT false NOT NULL,
    held_qty NUMERIC(15, 3) DEFAULT '0' NOT NULL CONSTRAINT stock_difference_held_qty_check CHECK (held_qty >= 0),
    deferred_qty NUMERIC(15, 3) DEFAULT '0' NOT NULL CONSTRAINT stock_difference_deferred_qty_check CHECK (deferred_qty >= 0),
    user_id INTEGER NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT stock_difference_pkey PRIMARY KEY (id),
    CONSTRAINT stock_difference_count_location_id_item_id_key UNIQUE (count_location_id, item_id),
    CONSTRAINT stock_difference_count_location_id_fkey FOREIGN KEY(count_location_id) REFERENCES stowmesh.count_location (id),
    CONSTRAINT stock_difference_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT stock_difference_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT stock_difference_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id)
);

CREATE INDEX stock_difference_item ON stowmesh.stock_difference (item_id, created_at);

-- Z5, Z17, Z22, Z25, Z31: rezervácia stratila krytie → preplánuje samostatná transakcia (writeoff_qty = manko na odpis)
CREATE TABLE stowmesh.replan_request (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    location_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    allocation_id BIGINT,
    writeoff_qty NUMERIC(12, 3) DEFAULT '0' NOT NULL CONSTRAINT replan_request_writeoff_qty_check CHECK (writeoff_qty >= 0 AND writeoff_qty <= 1000000),
    qty NUMERIC(12, 3) CONSTRAINT replan_request_qty_check CHECK (qty > 0 AND qty <= 1000000),
    for_allocation_id BIGINT,
    reason VARCHAR(20) NOT NULL CONSTRAINT replan_request_reason_check CHECK (reason IN ('count_shortage', 'reserved_by_other', 'not_found', 'tag_moved', 'expired')),
    status VARCHAR(20) DEFAULT 'open' NOT NULL CONSTRAINT replan_request_status_check CHECK (status IN ('open', 'done', 'cancelled')),
    cancel_reason VARCHAR(500),
    count_id BIGINT,
    created_by INTEGER NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    done_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT replan_request_pkey PRIMARY KEY (id),
    CONSTRAINT replan_request_ck1 CHECK ((status = 'open') = (done_at IS NULL)),
    CONSTRAINT replan_request_ck2 CHECK (reason <> 'count_shortage' OR (writeoff_qty > 0 AND count_id IS NOT NULL)),
    CONSTRAINT replan_request_ck3 CHECK (reason NOT IN ('reserved_by_other', 'not_found', 'tag_moved', 'expired') OR allocation_id IS NOT NULL),
    CONSTRAINT replan_request_ck4 CHECK (NOT (status IN ('cancelled')) OR cancel_reason IS NOT NULL),
    CONSTRAINT replan_request_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT replan_request_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT replan_request_allocation_id_fkey FOREIGN KEY(allocation_id) REFERENCES stowmesh.allocation (id),
    CONSTRAINT replan_request_for_allocation_id_fkey FOREIGN KEY(for_allocation_id) REFERENCES stowmesh.allocation (id),
    CONSTRAINT replan_request_count_id_fkey FOREIGN KEY(count_id) REFERENCES stowmesh.count_doc (id),
    CONSTRAINT replan_request_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
);

CREATE INDEX replan_request_open ON stowmesh.replan_request (location_id, item_id) WHERE status = 'open';

-- Z22, Z37: „Nenašiel som“ blokuje rezerváciu (lokácia, artikel); nedopočítaný artikel iba eviduje
CREATE TABLE stowmesh.stock_check (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    location_id BIGINT NOT NULL,
    item_id BIGINT NOT NULL,
    reason VARCHAR(20) NOT NULL CONSTRAINT stock_check_reason_check CHECK (reason IN ('not_found', 'incomplete_count')),
    status VARCHAR(20) DEFAULT 'open' NOT NULL CONSTRAINT stock_check_status_check CHECK (status IN ('open', 'closed')),
    result VARCHAR(20) CONSTRAINT stock_check_result_check CHECK (result IN ('difference', 'was_there', 'superseded')),
    opened_by INTEGER NOT NULL,
    opened_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    count_location_id BIGINT,
    closed_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT stock_check_pkey PRIMARY KEY (id),
    CONSTRAINT stock_check_ck1 CHECK ((status = 'closed') = (closed_at IS NOT NULL AND result IS NOT NULL)),
    CONSTRAINT stock_check_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT stock_check_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT stock_check_opened_by_fkey FOREIGN KEY(opened_by) REFERENCES stowmesh.app_user (id),
    CONSTRAINT stock_check_count_location_id_fkey FOREIGN KEY(count_location_id) REFERENCES stowmesh.count_location (id)
);

CREATE UNIQUE INDEX stock_check_open ON stowmesh.stock_check (location_id, item_id, reason) WHERE status = 'open';

-- Z30: signály z bežnej práce (nemenné); skóre podozrenia sa z nich počíta, neukladá sa
CREATE TABLE stowmesh.stock_signal (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    occurred_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    location_id BIGINT NOT NULL,
    item_id BIGINT,
    kind VARCHAR(30) NOT NULL CONSTRAINT stock_signal_kind_check CHECK (kind IN ('pick_short', 'not_found', 'later_repeated', 'empty_denied', 'low_qty_mismatch', 'found_here', 'inactive_tag_scan', 'wrong_item_scan', 'other_location_pick', 'manual_entry', 'count_difference', 'incomplete_count', 'side_effect')),
    weight NUMERIC(6, 2) NOT NULL CONSTRAINT stock_signal_weight_check CHECK (weight > 0),
    user_id INTEGER,
    device_id INTEGER,
    count_location_id BIGINT,
    client_step_id UUID,
    note VARCHAR(500),
    CONSTRAINT stock_signal_pkey PRIMARY KEY (id),
    CONSTRAINT stock_signal_location_id_warehouse_id_fkey FOREIGN KEY(location_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT stock_signal_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT stock_signal_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT stock_signal_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT stock_signal_count_location_id_fkey FOREIGN KEY(count_location_id) REFERENCES stowmesh.count_location (id)
);

CREATE INDEX stock_signal_location ON stowmesh.stock_signal (location_id, item_id, occurred_at);

CREATE INDEX stock_signal_time ON stowmesh.stock_signal (warehouse_id, occurred_at);

-- Z31: presun celej nálepky (mení iba location.parent_id; zásoba a rezervácie bez zmeny) — nemenné
CREATE TABLE stowmesh.tag_move (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    tag_id BIGINT NOT NULL,
    from_parent_id BIGINT NOT NULL,
    to_parent_id BIGINT NOT NULL,
    count_location_id BIGINT,
    reason VARCHAR(500),
    user_id INTEGER NOT NULL,
    device_id INTEGER,
    session_id BIGINT,
    client_step_id UUID,
    moved_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT tag_move_pkey PRIMARY KEY (id),
    CONSTRAINT tag_move_ck1 CHECK (from_parent_id <> to_parent_id),
    CONSTRAINT tag_move_tag_id_warehouse_id_fkey FOREIGN KEY(tag_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT tag_move_from_parent_id_warehouse_id_fkey FOREIGN KEY(from_parent_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT tag_move_to_parent_id_warehouse_id_fkey FOREIGN KEY(to_parent_id, warehouse_id) REFERENCES stowmesh.location (id, warehouse_id),
    CONSTRAINT tag_move_count_location_id_fkey FOREIGN KEY(count_location_id) REFERENCES stowmesh.count_location (id),
    CONSTRAINT tag_move_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT tag_move_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT tag_move_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
);

CREATE INDEX tag_move_tag ON stowmesh.tag_move (tag_id, moved_at);

CREATE INDEX tag_move_from ON stowmesh.tag_move (from_parent_id, moved_at);

-- Z64: výpožička (docs/behaviour.md 3.9) — zásoba leží na lokácii druhu loan, kto ju má, eviduje tento riadok
CREATE TABLE stowmesh.loan (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    loan_no VARCHAR(40) NOT NULL,
    borrower_id INTEGER NOT NULL,
    item_id BIGINT NOT NULL,
    qty NUMERIC(12, 3) NOT NULL CONSTRAINT loan_qty_check CHECK (qty > 0),
    returned_qty NUMERIC(12, 3) DEFAULT '0' NOT NULL CONSTRAINT loan_returned_qty_check CHECK (returned_qty >= 0),
    lost_qty NUMERIC(12, 3) DEFAULT '0' NOT NULL CONSTRAINT loan_lost_qty_check CHECK (lost_qty >= 0),
    from_location_id BIGINT NOT NULL,
    due_on DATE,
    status VARCHAR(10) NOT NULL CONSTRAINT loan_status_check CHECK (status IN ('open', 'closed')),
    note VARCHAR(500),
    created_by INTEGER NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    closed_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT loan_pkey PRIMARY KEY (id),
    CONSTRAINT loan_loan_no_key UNIQUE (loan_no),
    CONSTRAINT loan_ck1 CHECK (returned_qty + lost_qty <= qty),
    CONSTRAINT loan_ck2 CHECK ((status = 'closed' AND closed_at IS NOT NULL AND returned_qty + lost_qty = qty)
                               OR (status = 'open' AND closed_at IS NULL AND returned_qty + lost_qty < qty)),
    CONSTRAINT loan_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT loan_borrower_id_fkey FOREIGN KEY(borrower_id) REFERENCES stowmesh.borrower (id),
    CONSTRAINT loan_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT loan_from_location_id_fkey FOREIGN KEY(from_location_id) REFERENCES stowmesh.location (id),
    CONSTRAINT loan_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
);

CREATE INDEX loan_open_borrower ON stowmesh.loan (borrower_id, due_on) WHERE status = 'open';

CREATE INDEX loan_open_item ON stowmesh.loan (item_id, warehouse_id) WHERE status = 'open';

CREATE INDEX loan_borrower ON stowmesh.loan (borrower_id, created_at);

-- Z63: výdaj bez dokladu z ERP (docs/behaviour.md 3.9); riadky výdaja = pohyby issue.
-- erp_system_id NULL = artikle vlastníka bez ERP (do ERP nejde nič); loan_id = strata požičanej veci (Z64)
CREATE TABLE stowmesh.stock_issue (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    warehouse_id SMALLINT NOT NULL,
    issue_no VARCHAR(40) NOT NULL,
    reason_code VARCHAR(20) NOT NULL,
    owner_id SMALLINT NOT NULL,
    erp_system_id SMALLINT,
    recipient VARCHAR(200),
    note VARCHAR(500),
    loan_id BIGINT,
    created_by INTEGER NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT stock_issue_pkey PRIMARY KEY (id),
    CONSTRAINT stock_issue_loan_id_fkey FOREIGN KEY(loan_id) REFERENCES stowmesh.loan (id),
    CONSTRAINT stock_issue_issue_no_key UNIQUE (issue_no),
    CONSTRAINT stock_issue_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT stock_issue_reason_code_fkey FOREIGN KEY(reason_code) REFERENCES stowmesh.issue_reason (code),
    CONSTRAINT stock_issue_owner_id_fkey FOREIGN KEY(owner_id) REFERENCES stowmesh.owner (id),
    CONSTRAINT stock_issue_erp_system_id_owner_id_fkey FOREIGN KEY(erp_system_id, owner_id) REFERENCES stowmesh.erp_system (id, owner_id),
    CONSTRAINT stock_issue_created_by_fkey FOREIGN KEY(created_by) REFERENCES stowmesh.app_user (id)
);

CREATE INDEX stock_issue_created ON stowmesh.stock_issue (warehouse_id, created_at);

-- Z6: druh adjust zaniká; Z13: odkaz na existujúci riadok zásoby tej istej dávky; Z26: opening;
-- Z35: príjem a jeho oprava nesú časť príjmu; Z30: ručne zadaný kód namiesto skenu
CREATE TABLE stowmesh.stock_movement (
    id BIGINT GENERATED ALWAYS AS IDENTITY (START WITH 1),
    occurred_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    warehouse_id SMALLINT NOT NULL,
    kind VARCHAR(20) NOT NULL CONSTRAINT stock_movement_kind_check CHECK (kind IN ('receipt', 'unreceive', 'putaway', 'move', 'tag', 'pick', 'unpick', 'ship', 'count', 'hold', 'release', 'return', 'opening', 'issue', 'lend', 'lend_return')),
    item_id BIGINT NOT NULL,
    lot_id BIGINT NOT NULL,
    stock_from_id BIGINT,
    stock_to_id BIGINT,
    qty NUMERIC(12, 3) NOT NULL CONSTRAINT stock_movement_qty_check CHECK (qty > 0 AND qty <= 1000000),
    from_location_id BIGINT,
    from_parcel_id BIGINT,
    to_location_id BIGINT,
    to_parcel_id BIGINT,
    from_hold VARCHAR(20),
    to_hold VARCHAR(20),
    reason_code VARCHAR(20),
    outbound_line_id BIGINT,
    allocation_id BIGINT,
    inbound_line_id BIGINT,
    receipt_part_id BIGINT,
    task_id BIGINT,
    count_id BIGINT,
    migration_id BIGINT,
    issue_id BIGINT,
    loan_id BIGINT,
    entry_method VARCHAR(10) DEFAULT 'scan' NOT NULL CONSTRAINT stock_movement_entry_method_check CHECK (entry_method IN ('scan', 'manual')),
    user_id INTEGER NOT NULL,
    device_id INTEGER,
    session_id BIGINT,
    client_step_id UUID,
    client_time TIMESTAMP WITH TIME ZONE,
    CONSTRAINT stock_movement_pkey PRIMARY KEY (id, occurred_at),
    CONSTRAINT stock_movement_lot_id_item_id_fkey FOREIGN KEY(lot_id, item_id) REFERENCES stowmesh.lot (id, item_id),
    CONSTRAINT stock_movement_stock_from_id_lot_id_fkey FOREIGN KEY(stock_from_id, lot_id) REFERENCES stowmesh.stock (id, lot_id),
    CONSTRAINT stock_movement_stock_to_id_lot_id_fkey FOREIGN KEY(stock_to_id, lot_id) REFERENCES stowmesh.stock (id, lot_id),
    CONSTRAINT stock_movement_ck1 CHECK ((CASE WHEN from_location_id IS NULL THEN 0 ELSE 1 END + CASE WHEN from_parcel_id IS NULL THEN 0 ELSE 1 END) <= 1),
    CONSTRAINT stock_movement_ck2 CHECK ((CASE WHEN to_location_id IS NULL THEN 0 ELSE 1 END + CASE WHEN to_parcel_id IS NULL THEN 0 ELSE 1 END) <= 1),
    CONSTRAINT stock_movement_ck3 CHECK ((CASE WHEN from_location_id IS NULL THEN 0 ELSE 1 END + CASE WHEN from_parcel_id IS NULL THEN 0 ELSE 1 END + CASE WHEN to_location_id IS NULL THEN 0 ELSE 1 END + CASE WHEN to_parcel_id IS NULL THEN 0 ELSE 1 END) >= 1),
    CONSTRAINT stock_movement_ck4 CHECK ((CASE WHEN stock_from_id IS NULL THEN 0 ELSE 1 END + CASE WHEN stock_to_id IS NULL THEN 0 ELSE 1 END) >= 1),
    CONSTRAINT stock_movement_ck5 CHECK (kind <> 'pick' OR (from_location_id IS NOT NULL AND to_parcel_id IS NOT NULL AND allocation_id IS NOT NULL)),
    CONSTRAINT stock_movement_ck6 CHECK (kind <> 'unpick' OR (from_parcel_id IS NOT NULL AND to_location_id IS NOT NULL AND outbound_line_id IS NOT NULL)),
    CONSTRAINT stock_movement_ck7 CHECK (kind <> 'ship' OR (from_parcel_id IS NOT NULL AND to_location_id IS NULL AND to_parcel_id IS NULL)),
    CONSTRAINT stock_movement_ck8 CHECK (kind <> 'receipt' OR (inbound_line_id IS NOT NULL AND receipt_part_id IS NOT NULL AND from_location_id IS NULL AND from_parcel_id IS NULL)),
    CONSTRAINT stock_movement_ck9 CHECK (kind <> 'opening' OR (migration_id IS NOT NULL AND from_location_id IS NULL AND from_parcel_id IS NULL)),
    CONSTRAINT stock_movement_ck10 CHECK (kind <> 'count' OR count_id IS NOT NULL),
    CONSTRAINT stock_movement_ck11 CHECK (kind <> 'unreceive' OR (inbound_line_id IS NOT NULL AND receipt_part_id IS NOT NULL AND from_location_id IS NOT NULL AND to_location_id IS NULL AND to_parcel_id IS NULL)),
    CONSTRAINT stock_movement_ck12 CHECK (kind NOT IN ('hold', 'release') OR from_hold IS DISTINCT FROM to_hold),
    CONSTRAINT stock_movement_ck13 CHECK ((kind = 'issue') = (issue_id IS NOT NULL)),
    CONSTRAINT stock_movement_ck14 CHECK (kind <> 'issue' OR (from_location_id IS NOT NULL AND to_location_id IS NULL AND to_parcel_id IS NULL)),
    CONSTRAINT stock_movement_ck15 CHECK (loan_id IS NULL OR kind IN ('lend', 'lend_return', 'issue')),
    CONSTRAINT stock_movement_ck16 CHECK (kind NOT IN ('lend', 'lend_return') OR (loan_id IS NOT NULL AND from_location_id IS NOT NULL AND to_location_id IS NOT NULL)),
    CONSTRAINT stock_movement_issue_id_fkey FOREIGN KEY(issue_id) REFERENCES stowmesh.stock_issue (id),
    CONSTRAINT stock_movement_loan_id_fkey FOREIGN KEY(loan_id) REFERENCES stowmesh.loan (id),
    CONSTRAINT stock_movement_warehouse_id_fkey FOREIGN KEY(warehouse_id) REFERENCES stowmesh.warehouse (id),
    CONSTRAINT stock_movement_item_id_fkey FOREIGN KEY(item_id) REFERENCES stowmesh.item (id),
    CONSTRAINT stock_movement_from_location_id_fkey FOREIGN KEY(from_location_id) REFERENCES stowmesh.location (id),
    CONSTRAINT stock_movement_from_parcel_id_fkey FOREIGN KEY(from_parcel_id) REFERENCES stowmesh.parcel (id),
    CONSTRAINT stock_movement_to_location_id_fkey FOREIGN KEY(to_location_id) REFERENCES stowmesh.location (id),
    CONSTRAINT stock_movement_to_parcel_id_fkey FOREIGN KEY(to_parcel_id) REFERENCES stowmesh.parcel (id),
    CONSTRAINT stock_movement_from_hold_fkey FOREIGN KEY(from_hold) REFERENCES stowmesh.hold_code (code),
    CONSTRAINT stock_movement_to_hold_fkey FOREIGN KEY(to_hold) REFERENCES stowmesh.hold_code (code),
    CONSTRAINT stock_movement_outbound_line_id_fkey FOREIGN KEY(outbound_line_id) REFERENCES stowmesh.outbound_line (id),
    CONSTRAINT stock_movement_allocation_id_fkey FOREIGN KEY(allocation_id) REFERENCES stowmesh.allocation (id),
    CONSTRAINT stock_movement_inbound_line_id_fkey FOREIGN KEY(inbound_line_id) REFERENCES stowmesh.inbound_line (id),
    CONSTRAINT stock_movement_receipt_part_id_fkey FOREIGN KEY(receipt_part_id) REFERENCES stowmesh.receipt_part (id),
    CONSTRAINT stock_movement_task_id_fkey FOREIGN KEY(task_id) REFERENCES stowmesh.task (id),
    CONSTRAINT stock_movement_count_id_fkey FOREIGN KEY(count_id) REFERENCES stowmesh.count_doc (id),
    CONSTRAINT stock_movement_user_id_fkey FOREIGN KEY(user_id) REFERENCES stowmesh.app_user (id),
    CONSTRAINT stock_movement_device_id_fkey FOREIGN KEY(device_id) REFERENCES stowmesh.device (id),
    CONSTRAINT stock_movement_session_id_fkey FOREIGN KEY(session_id) REFERENCES stowmesh.work_session (id)
);

CREATE INDEX stock_movement_stock_from ON stowmesh.stock_movement (stock_from_id) WHERE stock_from_id IS NOT NULL;

CREATE INDEX stock_movement_step ON stowmesh.stock_movement (client_step_id) WHERE client_step_id IS NOT NULL;

CREATE INDEX stock_movement_stock_to ON stowmesh.stock_movement (stock_to_id) WHERE stock_to_id IS NOT NULL;

CREATE INDEX stock_movement_issue ON stowmesh.stock_movement (issue_id) WHERE issue_id IS NOT NULL;

CREATE INDEX stock_movement_loan ON stowmesh.stock_movement (loan_id) WHERE loan_id IS NOT NULL;

CREATE INDEX stock_movement_line ON stowmesh.stock_movement (outbound_line_id) WHERE outbound_line_id IS NOT NULL;

CREATE INDEX stock_movement_item ON stowmesh.stock_movement (item_id, occurred_at);

CREATE INDEX stock_movement_from_loc ON stowmesh.stock_movement (from_location_id, occurred_at) WHERE from_location_id IS NOT NULL;
CREATE INDEX stock_movement_user_pick ON stowmesh.stock_movement (user_id, occurred_at) INCLUDE (item_id, from_location_id) WHERE kind = 'pick';

CREATE INDEX stock_movement_to_loc ON stowmesh.stock_movement (to_location_id, occurred_at) WHERE to_location_id IS NOT NULL;

CREATE INDEX stock_movement_part ON stowmesh.stock_movement (receipt_part_id) WHERE receipt_part_id IS NOT NULL;

ALTER TABLE stowmesh.task ADD CONSTRAINT task_count_id_fkey FOREIGN KEY(count_id) REFERENCES stowmesh.count_doc (id);

CREATE OR REPLACE FUNCTION stowmesh.forbid_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION USING MESSAGE = TG_TABLE_NAME || ' je nemenná tabuľka (iba INSERT)',
                          ERRCODE = 'insufficient_privilege';
END $$;

CREATE TRIGGER stock_movement_immutable BEFORE UPDATE OR DELETE ON stowmesh.stock_movement FOR EACH ROW EXECUTE FUNCTION stowmesh.forbid_change();

CREATE TRIGGER stock_movement_no_truncate BEFORE TRUNCATE ON stowmesh.stock_movement FOR EACH STATEMENT EXECUTE FUNCTION stowmesh.forbid_change();

CREATE TRIGGER status_history_immutable BEFORE UPDATE OR DELETE ON stowmesh.status_history FOR EACH ROW EXECUTE FUNCTION stowmesh.forbid_change();

CREATE TRIGGER status_history_no_truncate BEFORE TRUNCATE ON stowmesh.status_history FOR EACH STATEMENT EXECUTE FUNCTION stowmesh.forbid_change();

-- Z35: voľné = na lokácii, bez blokovania, z dávky, ktorú ERP potvrdilo (alebo potvrdenie nepotrebuje)
CREATE VIEW stowmesh.item_stock AS
SELECT s.item_id, s.warehouse_id,
       SUM(CASE WHEN s.location_id IS NOT NULL THEN s.qty END)                                   AS on_hand,
       SUM(s.allocated_qty)                                                                       AS allocated,
       SUM(CASE WHEN s.location_id IS NOT NULL AND s.hold_code IS NULL
                 AND (lt.receipt_part_id IS NULL OR lt.erp_confirmed_at IS NOT NULL)
                THEN s.qty - s.allocated_qty END)                                                 AS available,
       SUM(CASE WHEN s.location_id IS NOT NULL AND lt.receipt_part_id IS NOT NULL
                 AND lt.erp_confirmed_at IS NULL THEN s.qty END)                                  AS erp_pending,
       SUM(CASE WHEN s.hold_code IS NOT NULL THEN s.qty END)                                      AS held,
       MIN(s.held_at)                                                                             AS oldest_hold,
       SUM(CASE WHEN s.parcel_id IS NOT NULL THEN s.qty END)                                      AS in_parcels
  FROM stowmesh.stock s
  JOIN stowmesh.lot lt ON lt.id = s.lot_id
 WHERE s.qty > 0  -- prázdne riadky (Z13) nič nepridajú, podmienka zapne index stock_item
 GROUP BY s.item_id, s.warehouse_id;

-- E2: pravidlá podľa druhu, zóny a trasy čítajú pre nálepku jej rodiča
CREATE VIEW stowmesh.location_effective AS
SELECT l.id, l.warehouse_id, l.code, l.kind,
       COALESCE(p.id, l.id)             AS effective_id,
       COALESCE(p.code, l.code)         AS effective_code,
       COALESCE(p.kind, l.kind)         AS effective_kind,
       COALESCE(p.zone_id, l.zone_id)   AS zone_id,
       COALESCE(p.walk_seq, l.walk_seq) AS walk_seq,
       COALESCE(p.space_id, l.space_id) AS space_id,
       CASE WHEN l.is_active AND COALESCE(p.is_active, true) THEN 1 ELSE 0 END AS is_active
  FROM stowmesh.location l
  LEFT JOIN stowmesh.location p ON p.id = l.parent_id;

CREATE VIEW stowmesh.parcel_summary AS
SELECT p.id AS parcel_id, p.sscc, p.outbound_order_id, p.shipment_id, p.status,
       COALESCE(SUM(s.qty), 0)                                         AS units,
       COALESCE(pt.tare_kg, 0) + COALESCE(SUM(s.qty * i.weight_kg), 0) AS weight_kg
  FROM stowmesh.parcel p
  LEFT JOIN stowmesh.parcel_type pt ON pt.code = p.parcel_type_code
  LEFT JOIN stowmesh.stock s ON s.parcel_id = p.id
  LEFT JOIN stowmesh.item  i ON i.id = s.item_id
 GROUP BY p.id, p.sscc, p.outbound_order_id, p.shipment_id, p.status, pt.tare_kg;

CREATE VIEW stowmesh.outbound_order_progress AS
SELECT l.order_id,
       COUNT(*)              AS line_count,
       SUM(l.qty_ordered)    AS qty_ordered,
       SUM(l.qty_allocated)  AS qty_allocated,
       SUM(l.qty_picked)     AS qty_picked,
       SUM(l.qty_short)      AS qty_short,
       ROUND(100 * SUM(l.qty_picked) / SUM(l.qty_ordered), 1) AS fill_pct
  FROM stowmesh.outbound_line l
 WHERE l.status NOT IN ('cancelled', 'error')
 GROUP BY l.order_id;

-- R18, Z19: pokrytie = celá lokácia regálu dokončená (nie počítanie jedného artikla, nie nálepka)
CREATE VIEW stowmesh.location_last_count AS
SELECT loc.id AS location_id, loc.code, MAX(cl.done_at) AS last_counted_at
  FROM stowmesh.location loc
  LEFT JOIN stowmesh.count_location cl ON cl.location_id = loc.id AND cl.status = 'done' AND cl.scope = 'full'
 WHERE loc.kind <> 'tag'
 GROUP BY loc.id, loc.code;

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'stowmesh_app') THEN CREATE ROLE stowmesh_app NOLOGIN; END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'stowmesh_read') THEN CREATE ROLE stowmesh_read NOLOGIN; END IF;
END $$;

GRANT USAGE ON SCHEMA stowmesh TO stowmesh_app, stowmesh_read;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA stowmesh TO stowmesh_app;

GRANT USAGE ON ALL SEQUENCES IN SCHEMA stowmesh TO stowmesh_app;

REVOKE UPDATE, DELETE, TRUNCATE ON stowmesh.stock_movement, stowmesh.status_history FROM stowmesh_app;

REVOKE UPDATE, DELETE, TRUNCATE ON stowmesh.count_entry_log, stowmesh.stock_difference, stowmesh.stock_signal, stowmesh.tag_move FROM stowmesh_app;

REVOKE DELETE, TRUNCATE ON stowmesh.allocation FROM stowmesh_app;

REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON stowmesh.status_transition FROM stowmesh_app;

GRANT SELECT ON ALL TABLES IN SCHEMA stowmesh TO stowmesh_read;

-- Čítací účet nevidí odtlačky PIN-ov a tokenov ani kódy osobných kariet: na týchto dvoch tabuľkách má právo iba na
-- ostatné stĺpce.
REVOKE SELECT ON stowmesh.app_user, stowmesh.api_token FROM stowmesh_read;

DO $$ DECLARE t text; cols text; BEGIN
    FOREACH t IN ARRAY ARRAY['app_user', 'api_token'] LOOP
        SELECT string_agg(quote_ident(column_name), ', ' ORDER BY ordinal_position) INTO cols
          FROM information_schema.columns
         WHERE table_schema = 'stowmesh' AND table_name = t AND column_name NOT IN ('pin_hash', 'token_hash', 'badge');
        EXECUTE format('GRANT SELECT (%s) ON stowmesh.%I TO stowmesh_read', cols, t);
    END LOOP;
END $$;

INSERT INTO stowmesh.status_transition (entity, from_status, to_status) VALUES
  ('outbound_order', '*', 'new'),
  ('outbound_order', 'new', 'allocated'),
  ('outbound_order', 'new', 'short'),
  ('outbound_order', 'short', 'allocated'),
  ('outbound_order', 'allocated', 'short'),
  ('outbound_order', 'allocated', 'released'),
  ('outbound_order', 'released', 'allocated'),
  ('outbound_order', 'released', 'picking'),
  ('outbound_order', 'picking', 'picked'),
  ('outbound_order', 'picked', 'packed'),
  ('outbound_order', 'packed', 'confirmed'),
  ('outbound_order', 'confirmed', 'shipped'),
  ('outbound_order', 'new', 'cancelled'),
  ('outbound_order', 'short', 'cancelled'),
  ('outbound_order', 'allocated', 'cancelled'),
  ('outbound_order', 'released', 'cancelled'),
  ('outbound_order', 'picking', 'cancel_pending'),
  ('outbound_order', 'picked', 'cancel_pending'),
  ('outbound_order', 'packed', 'cancel_pending'),
  ('outbound_order', 'cancel_pending', 'cancelled'),
  ('outbound_line', '*', 'open'),
  ('outbound_line', '*', 'error'),
  ('outbound_line', 'open', 'allocated'),
  ('outbound_line', 'open', 'short'),
  ('outbound_line', 'allocated', 'short'),
  ('outbound_line', 'short', 'allocated'),
  ('outbound_line', 'allocated', 'open'),
  ('outbound_line', 'allocated', 'picked'),
  ('outbound_line', 'short', 'picked'),
  ('outbound_line', 'error', 'open'),
  ('outbound_line', 'open', 'cancelled'),
  ('outbound_line', 'allocated', 'cancelled'),
  ('outbound_line', 'short', 'cancelled'),
  ('outbound_line', 'error', 'cancelled'),
  ('outbound_line', 'picked', 'cancelled'),
  ('allocation', '*', 'open'),
  ('allocation', 'open', 'done'),
  ('allocation', 'open', 'cancelled'),
  ('loan', '*', 'open'),
  ('loan', 'open', 'closed'),
  ('inbound_order', '*', 'expected'),
  ('inbound_order', 'expected', 'receiving'),
  ('inbound_order', 'receiving', 'received'),
  ('inbound_order', 'received', 'receiving'),
  ('inbound_order', 'received', 'closed'),
  ('inbound_order', 'expected', 'cancelled'),
  ('inbound_line', '*', 'open'),
  ('inbound_line', '*', 'error'),
  ('inbound_line', 'open', 'partial'),
  ('inbound_line', 'open', 'complete'),
  ('inbound_line', 'partial', 'complete'),
  ('inbound_line', 'partial', 'open'),
  ('inbound_line', 'complete', 'partial'),
  ('inbound_line', 'complete', 'open'),
  ('inbound_line', 'error', 'open'),
  ('inbound_line', 'open', 'cancelled'),
  ('inbound_line', 'error', 'cancelled'),
  ('receipt_part', '*', 'open'),
  ('receipt_part', 'open', 'queued'),
  ('receipt_part', 'queued', 'confirmed'),
  ('receipt_part', 'queued', 'rejected'),
  ('receipt_part', 'rejected', 'queued'),
  ('receipt_part', 'rejected', 'confirmed'),
  ('wave', '*', 'open'),
  ('wave', 'open', 'released'),
  ('wave', 'released', 'open'),
  ('wave', 'released', 'picking'),
  ('wave', 'released', 'done'),
  ('wave', 'picking', 'done'),
  ('wave', 'open', 'cancelled'),
  ('wave', 'released', 'cancelled'),
  ('pick_run', '*', 'open'),
  ('pick_run', 'open', 'assigned'),
  ('pick_run', 'assigned', 'open'),
  ('pick_run', 'open', 'in_progress'),
  ('pick_run', 'assigned', 'in_progress'),
  ('pick_run', 'in_progress', 'open'),
  ('pick_run', 'in_progress', 'done'),
  ('pick_run', 'open', 'done'),
  ('pick_run', 'assigned', 'done'),
  ('pick_run', 'open', 'cancelled'),
  ('pick_run', 'assigned', 'cancelled'),
  ('pick_run', 'in_progress', 'cancelled'),
  ('count_doc', '*', 'planned'),
  ('count_doc', 'planned', 'counting'),
  ('count_doc', 'counting', 'closed'),
  ('count_doc', 'planned', 'cancelled'),
  ('count_doc', 'counting', 'cancelled'),
  ('count_location', '*', 'pending'),
  ('count_location', '*', 'counting'),
  ('count_location', 'pending', 'counting'),
  ('count_location', 'counting', 'done'),
  ('count_location', 'counting', 'incomplete'),
  ('count_location', 'pending', 'cancelled'),
  ('count_location', 'counting', 'cancelled'),
  ('replan_request', '*', 'open'),
  ('replan_request', 'open', 'done'),
  ('replan_request', 'open', 'cancelled'),
  ('parcel', '*', 'open'),
  ('parcel', 'open', 'closed'),
  ('parcel', 'closed', 'open'),
  ('parcel', 'closed', 'shipped'),
  ('parcel', 'open', 'cancelled'),
  ('parcel', 'closed', 'cancelled'),
  ('shipment', '*', 'open'),
  ('shipment', 'open', 'shipped'),
  ('shipment', 'open', 'cancelled'),
  ('task', '*', 'open'),
  ('task', 'open', 'assigned'),
  ('task', 'assigned', 'open'),
  ('task', 'assigned', 'in_progress'),
  ('task', 'open', 'in_progress'),
  ('task', 'in_progress', 'done'),
  ('task', 'open', 'cancelled'),
  ('task', 'assigned', 'cancelled'),
  ('task', 'in_progress', 'cancelled');
