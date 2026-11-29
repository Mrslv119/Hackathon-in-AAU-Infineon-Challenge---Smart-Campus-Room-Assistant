-- DRAFT for the future PostgreSQL storage. It has not been run against a database yet; check it
-- while implementing booking.storage.base.Storage. One table per entity of the Storage interface.
-- Times are milliseconds since 1970 (bigint), exactly as the backend uses them.

CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE TABLE callers (
    id              text PRIMARY KEY,
    name            text NOT NULL,
    email           text NOT NULL DEFAULT '',
    role            text NOT NULL CHECK (role IN ('student', 'staff')),
    matrikelnummer  text
);

CREATE TABLE resources (
    id               text PRIMARY KEY,
    position         integer GENERATED ALWAYS AS IDENTITY,       -- list_resources(): creation order
    kind             text NOT NULL CHECK (kind IN ('room', 'equipment')),
    name             text NOT NULL,
    in_service       boolean NOT NULL DEFAULT true,
    number_of_seats  integer,                                    -- rooms
    inventory_number text                                        -- equipment
);

CREATE TABLE resource_staff (
    resource_id text NOT NULL REFERENCES resources (id),
    caller_id   text NOT NULL REFERENCES callers (id),
    PRIMARY KEY (resource_id, caller_id)
);

CREATE TABLE reservations (
    id                               text PRIMARY KEY,
    requester_id                     text NOT NULL REFERENCES callers (id),
    resource_id                      text NOT NULL REFERENCES resources (id),
    date_n_time_start                bigint NOT NULL,
    date_n_time_end                  bigint NOT NULL CHECK (date_n_time_end > date_n_time_start),
    seats                            integer,
    created_at                       bigint NOT NULL,
    ghost_reservation                boolean NOT NULL DEFAULT false,
    when_marked_as_ghost_reservation bigint,
    monitor_from                     bigint,
    status                           text NOT NULL CHECK (status IN ('active', 'completed', 'cancelled', 'cancelled_ghost')),
    cancelled_at                     bigint,
    dismissed                        boolean NOT NULL DEFAULT false,
    -- two active reservations of one resource never overlap (also when two requests arrive together)
    EXCLUDE USING gist (resource_id WITH =, int8range(date_n_time_start, date_n_time_end) WITH &&) WHERE (status = 'active')
);
CREATE INDEX reservations_requester ON reservations (requester_id, date_n_time_start);

-- Detections of the sensor boards; the backend only needs the last two hours.
CREATE TABLE detections (
    id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    room_id text NOT NULL REFERENCES resources (id),
    value   smallint NOT NULL CHECK (value IN (0, 1)),
    at_ms   bigint NOT NULL
);
CREATE INDEX detections_room_time ON detections (room_id, at_ms);

CREATE TABLE lost_items (
    id                        text PRIMARY KEY,
    name                      text NOT NULL,
    founder_id                text NOT NULL REFERENCES callers (id),
    where_was_found           text NOT NULL REFERENCES resources (id),
    date_of_found             text NOT NULL,                     -- 'YYYY-MM-DD'
    time_of_found             text,                              -- 'HH:MM'
    description               text NOT NULL,
    receiver_id               text REFERENCES callers (id),
    date_of_return            bigint,
    corresponding_request_id  text,
    status                    text NOT NULL CHECK (status IN ('Lost', 'Returned')),
    created_at                bigint NOT NULL
);
CREATE TABLE lost_item_staff (
    lost_item_id text NOT NULL REFERENCES lost_items (id),
    caller_id    text NOT NULL REFERENCES callers (id),
    PRIMARY KEY (lost_item_id, caller_id)
);

CREATE TABLE lost_item_requests (
    id               text PRIMARY KEY,
    name             text NOT NULL,
    requester_id     text NOT NULL REFERENCES callers (id),
    where_was_lost   text NOT NULL REFERENCES resources (id),
    date_of_loss     text NOT NULL,
    time_of_loss     text,
    description      text NOT NULL,
    lost_item_id     text REFERENCES lost_items (id),
    created_at       bigint NOT NULL,
    status           text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'cancelled')),
    dismissed        boolean NOT NULL DEFAULT false
);
CREATE INDEX lost_item_requests_requester ON lost_item_requests (requester_id, created_at);

CREATE TABLE boards (
    id       text PRIMARY KEY,
    room_id  text REFERENCES resources (id),
    epoch    integer NOT NULL DEFAULT 0,
    override text NOT NULL DEFAULT 'auto' CHECK (override IN ('auto', 'on', 'off'))
);

-- Storage.detection_average(room, start, end):
--   SELECT count(*), avg(value) FROM detections WHERE room_id = $1 AND at_ms BETWEEN $2 AND $3;
-- Storage.active_reservations(resource, start, end):
--   SELECT * FROM reservations WHERE resource_id = $1 AND status = 'active'
--     AND date_n_time_start < $3 AND date_n_time_end > $2 ORDER BY created_at;
