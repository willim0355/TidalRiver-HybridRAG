BEGIN TRANSACTION;
CREATE TABLE gridpoints (
            id INTEGER PRIMARY KEY,
            reach_name TEXT NOT NULL,
            chainage REAL NOT NULL,
            x REAL, y REAL
        );
INSERT INTO "gridpoints" VALUES(1,'DemoEast',0.0,0.0,0.0);
INSERT INTO "gridpoints" VALUES(2,'DemoEast',1000.0,1000.0,0.0);
INSERT INTO "gridpoints" VALUES(3,'DemoMiddle',0.0,1000.0,0.0);
INSERT INTO "gridpoints" VALUES(4,'DemoMiddle',1000.0,2000.0,0.0);
INSERT INTO "gridpoints" VALUES(5,'DemoWest',0.0,2000.0,0.0);
INSERT INTO "gridpoints" VALUES(6,'DemoWest',1000.0,3000.0,0.0);
CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE nh_daily (
            id INTEGER PRIMARY KEY,
            gridpoint_id INTEGER NOT NULL,
            date TEXT NOT NULL,
            avg_value REAL,
            min_value REAL,
            max_value REAL
        );
INSERT INTO "nh_daily" VALUES(1,1,'2023-01-01',0.2,1.500000000000000223e-01,0.25);
INSERT INTO "nh_daily" VALUES(2,1,'2023-01-02',0.21,1.599999999999999755e-01,0.26);
INSERT INTO "nh_daily" VALUES(3,1,'2023-01-03',0.22,1.699999999999999844e-01,0.27);
INSERT INTO "nh_daily" VALUES(4,1,'2023-01-04',0.23,0.18,0.28);
INSERT INTO "nh_daily" VALUES(5,1,'2023-01-05',0.24,0.19,0.29);
INSERT INTO "nh_daily" VALUES(6,1,'2023-01-06',0.25,0.2,0.3);
INSERT INTO "nh_daily" VALUES(7,1,'2023-01-07',0.26,2.1000000000000002e-01,0.31);
INSERT INTO "nh_daily" VALUES(8,2,'2023-01-01',0.4,3.500000000000000334e-01,0.45);
INSERT INTO "nh_daily" VALUES(9,2,'2023-01-02',0.41,0.36,4.599999999999999644e-01);
INSERT INTO "nh_daily" VALUES(10,2,'2023-01-03',0.42,0.37,0.47);
INSERT INTO "nh_daily" VALUES(11,2,'2023-01-04',0.43,0.38,0.48);
INSERT INTO "nh_daily" VALUES(12,2,'2023-01-05',0.44,0.39,0.49);
INSERT INTO "nh_daily" VALUES(13,2,'2023-01-06',0.45,0.4,0.5);
INSERT INTO "nh_daily" VALUES(14,2,'2023-01-07',0.46,4.100000000000000311e-01,0.51);
INSERT INTO "nh_daily" VALUES(15,3,'2023-01-01',0.6,5.499999999999999333e-01,0.65);
INSERT INTO "nh_daily" VALUES(16,3,'2023-01-02',0.61,5.599999999999999422e-01,0.66);
INSERT INTO "nh_daily" VALUES(17,3,'2023-01-03',0.62,0.57,0.67);
INSERT INTO "nh_daily" VALUES(18,3,'2023-01-04',0.63,0.58,0.68);
INSERT INTO "nh_daily" VALUES(19,3,'2023-01-05',0.64,0.59,6.900000000000000578e-01);
INSERT INTO "nh_daily" VALUES(20,3,'2023-01-06',0.65,0.6,7.000000000000000667e-01);
INSERT INTO "nh_daily" VALUES(21,3,'2023-01-07',0.66,0.61,7.100000000000000755e-01);
INSERT INTO "nh_daily" VALUES(22,4,'2023-01-01',0.8,0.75,8.500000000000000889e-01);
INSERT INTO "nh_daily" VALUES(23,4,'2023-01-02',0.81,0.76,8.600000000000000977e-01);
INSERT INTO "nh_daily" VALUES(24,4,'2023-01-03',0.82,7.699999999999999067e-01,0.87);
INSERT INTO "nh_daily" VALUES(25,4,'2023-01-04',0.83,7.799999999999999156e-01,0.88);
INSERT INTO "nh_daily" VALUES(26,4,'2023-01-05',0.84,7.899999999999999245e-01,0.89);
INSERT INTO "nh_daily" VALUES(27,4,'2023-01-06',0.85,7.999999999999999333e-01,0.9);
INSERT INTO "nh_daily" VALUES(28,4,'2023-01-07',0.86,8.099999999999999422e-01,0.91);
INSERT INTO "nh_daily" VALUES(29,5,'2023-01-01',1.0,0.95,1.05);
INSERT INTO "nh_daily" VALUES(30,5,'2023-01-02',1.01,0.96,1.06);
INSERT INTO "nh_daily" VALUES(31,5,'2023-01-03',1.02,0.97,1.07);
INSERT INTO "nh_daily" VALUES(32,5,'2023-01-04',1.03,0.98,1.08);
INSERT INTO "nh_daily" VALUES(33,5,'2023-01-05',1.04,0.99,1.09);
INSERT INTO "nh_daily" VALUES(34,5,'2023-01-06',1.05,1.0,1.1);
INSERT INTO "nh_daily" VALUES(35,5,'2023-01-07',1.06,1.01,1.11);
INSERT INTO "nh_daily" VALUES(36,6,'2023-01-01',1.2,1.15,1.25);
INSERT INTO "nh_daily" VALUES(37,6,'2023-01-02',1.21,1.16,1.26);
INSERT INTO "nh_daily" VALUES(38,6,'2023-01-03',1.22,1.17,1.27);
INSERT INTO "nh_daily" VALUES(39,6,'2023-01-04',1.23,1.18,1.28);
INSERT INTO "nh_daily" VALUES(40,6,'2023-01-05',1.24,1.19,1.29);
INSERT INTO "nh_daily" VALUES(41,6,'2023-01-06',1.25,1.2,1.3);
INSERT INTO "nh_daily" VALUES(42,6,'2023-01-07',1.26,1.21,1.31);
CREATE TABLE nodes (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            x REAL, y REAL, type TEXT
        );
INSERT INTO "nodes" VALUES(1,'Node1',0.0,0.0,'junction');
INSERT INTO "nodes" VALUES(2,'Node2',1000.0,0.0,'junction');
INSERT INTO "nodes" VALUES(3,'Node3',2000.0,0.0,'junction');
INSERT INTO "nodes" VALUES(4,'Node4',3000.0,0.0,'junction');
CREATE TABLE reach_coordinates (
            id INTEGER PRIMARY KEY,
            reach_name TEXT NOT NULL,
            seq INTEGER NOT NULL,
            x REAL, y REAL, chainage REAL
        );
INSERT INTO "reach_coordinates" VALUES(1,'DemoEast',0,0.0,0.0,0.0);
INSERT INTO "reach_coordinates" VALUES(2,'DemoEast',1,1000.0,0.0,1000.0);
INSERT INTO "reach_coordinates" VALUES(3,'DemoMiddle',0,1000.0,0.0,0.0);
INSERT INTO "reach_coordinates" VALUES(4,'DemoMiddle',1,2000.0,0.0,1000.0);
INSERT INTO "reach_coordinates" VALUES(5,'DemoWest',0,2000.0,0.0,0.0);
INSERT INTO "reach_coordinates" VALUES(6,'DemoWest',1,3000.0,0.0,1000.0);
CREATE TABLE reaches (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            start_node TEXT,
            end_node TEXT,
            length_m REAL,
            start_chainage REAL,
            end_chainage REAL
        );
INSERT INTO "reaches" VALUES(1,'DemoEast','''Node1'', 0','''Node2'', 0',1000.0,0.0,1000.0);
INSERT INTO "reaches" VALUES(2,'DemoMiddle','''Node2'', 0','''Node3'', 0',1000.0,0.0,1000.0);
INSERT INTO "reaches" VALUES(3,'DemoWest','''Node3'', 0','''Node4'', 0',1000.0,0.0,1000.0);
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
COMMIT;
