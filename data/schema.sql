CREATE TABLE reaches (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            start_node TEXT,
            end_node TEXT,
            length_m REAL,
            start_chainage REAL,
            end_chainage REAL
        );
CREATE TABLE nodes (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            x REAL, y REAL, type TEXT
        );
CREATE TABLE gridpoints (
            id INTEGER PRIMARY KEY,
            reach_name TEXT NOT NULL,
            chainage REAL NOT NULL,
            x REAL, y REAL
        );
CREATE TABLE reach_coordinates (
            id INTEGER PRIMARY KEY,
            reach_name TEXT NOT NULL,
            seq INTEGER NOT NULL,
            x REAL, y REAL, chainage REAL
        );
CREATE TABLE nh_daily (
            id INTEGER PRIMARY KEY,
            gridpoint_id INTEGER NOT NULL,
            date TEXT NOT NULL,
            avg_value REAL,
            min_value REAL,
            max_value REAL
        );
CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT);
CREATE INDEX idx_nh_gp_date ON nh_daily(gridpoint_id, date);
CREATE INDEX idx_nh_date ON nh_daily(date);
CREATE INDEX idx_gp_reach ON gridpoints(reach_name);
CREATE INDEX idx_gp_reach_chainage ON gridpoints(reach_name, chainage);
CREATE INDEX idx_rc_reach ON reach_coordinates(reach_name, seq);
CREATE VIEW v_nh_daily AS
        SELECT
            n.id              AS record_id,
            n.date            AS date,
            g.reach_name      AS reach_name,
            g.id              AS gridpoint_id,
            g.chainage        AS chainage_m,
            g.x               AS x,
            g.y               AS y,
            ROUND(n.avg_value, 4) AS nh_avg,
            ROUND(n.min_value, 4) AS nh_min,
            ROUND(n.max_value, 4) AS nh_max
        FROM nh_daily n
        JOIN gridpoints g ON g.id = n.gridpoint_id;
CREATE VIEW v_reach_daily AS
        SELECT
            date,
            reach_name,
            ROUND(AVG(nh_avg), 4) AS nh_mean,
            ROUND(MIN(nh_min), 4) AS nh_min,
            ROUND(MAX(nh_max), 4) AS nh_max,
            COUNT(*)              AS point_count
        FROM v_nh_daily
        GROUP BY date, reach_name;
CREATE VIEW v_network_daily AS
        SELECT
            date,
            ROUND(AVG(nh_avg), 4) AS nh_mean,
            ROUND(MIN(nh_min), 4) AS nh_min,
            ROUND(MAX(nh_max), 4) AS nh_max,
            COUNT(*)              AS point_count
        FROM v_nh_daily
        GROUP BY date;
