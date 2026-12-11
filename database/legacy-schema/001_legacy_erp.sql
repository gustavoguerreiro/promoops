-- Fictional legacy ERP schema (simulation). Owned by the legacy-erp simulator, never by the application.
-- Deliberate legacy conventions the integration layer must translate (spec 2a §3):
--   * terse upper-case names (ORDHDR, ORDLIN, ORDSTH, CUSMST, STSMST)
--   * blank-padded CHAR keys and text
--   * dates as CHAR(8) 'YYYYMMDD', '00000000' meaning "no date"
--   * timestamps as CHAR(14) 'YYYYMMDDHHMMSS' in ERP-local time (America/New_York), no zone
--   * numeric status codes with a separate description table
--   * customer PO numbers stored without the 'PO-' prefix
-- Idempotent: safe to run at every simulator start.

CREATE TABLE IF NOT EXISTS CUSMST (
    CUST_NO  CHAR(8)  PRIMARY KEY,
    CUST_NM  CHAR(40) NOT NULL,
    CUST_ST  CHAR(2)  NOT NULL DEFAULT '  ',
    ACT_FLG  CHAR(1)  NOT NULL DEFAULT 'Y'
);

CREATE TABLE IF NOT EXISTS STSMST (
    STAT_CD  SMALLINT PRIMARY KEY,
    STAT_DS  CHAR(20) NOT NULL
);

CREATE TABLE IF NOT EXISTS ORDHDR (
    ORD_NO      CHAR(10)     PRIMARY KEY,           -- factory order number
    PO_NO       CHAR(12)     NOT NULL,              -- customer PO, no prefix, blank padded
    CUST_NO     CHAR(8)      NOT NULL REFERENCES CUSMST (CUST_NO),
    ORD_DT      CHAR(8)      NOT NULL,
    REQ_DT      CHAR(8)      NOT NULL DEFAULT '00000000',   -- requested in-hands date
    CUR_CD      CHAR(3)      NOT NULL DEFAULT 'USD',
    STAT_CD     SMALLINT     NOT NULL,              -- no FK: the ERP tolerates codes missing from STSMST
    EXP_SHP_DT  CHAR(8)      NOT NULL DEFAULT '00000000',
    EXP_DLV_DT  CHAR(8)      NOT NULL DEFAULT '00000000',
    NOTE_TX     VARCHAR(255) NOT NULL DEFAULT '',
    UPD_TS      CHAR(14)     NOT NULL
);
CREATE INDEX IF NOT EXISTS ORDHDR_X1 ON ORDHDR (PO_NO);
CREATE INDEX IF NOT EXISTS ORDHDR_X2 ON ORDHDR (STAT_CD);

CREATE TABLE IF NOT EXISTS ORDLIN (
    ORD_NO   CHAR(10)      NOT NULL REFERENCES ORDHDR (ORD_NO),
    LIN_NO   SMALLINT      NOT NULL,
    ITM_NO   CHAR(20)      NOT NULL,
    ITM_DS   CHAR(40)      NOT NULL,
    QTY_ORD  NUMERIC(9, 0) NOT NULL,
    QTY_SHP  NUMERIC(9, 0) NOT NULL DEFAULT 0,
    UNT_PRC  NUMERIC(11, 4) NOT NULL,
    DECO_CD  CHAR(4)       NOT NULL DEFAULT '    ',
    PRIMARY KEY (ORD_NO, LIN_NO)
);

-- Client references of orders submitted by integrations (spec 4c): the ERP's idempotency key.
CREATE TABLE IF NOT EXISTS ORDREF (
    CLI_REF  CHAR(14)       PRIMARY KEY,
    ORD_NO   CHAR(10)       NOT NULL REFERENCES ORDHDR (ORD_NO),
    PO_NO    CHAR(12)       NOT NULL,
    TOT_AM   NUMERIC(13, 2) NOT NULL,
    CRT_TS   CHAR(14)       NOT NULL
);
CREATE SEQUENCE IF NOT EXISTS PO_NO_SEQ START WITH 700001;
CREATE SEQUENCE IF NOT EXISTS ORD_NO_SEQ START WITH 7000001;

CREATE TABLE IF NOT EXISTS ORDSTH (
    ORD_NO   CHAR(10)  NOT NULL REFERENCES ORDHDR (ORD_NO),
    SEQ_NO   SMALLINT  NOT NULL,
    STAT_CD  SMALLINT  NOT NULL,
    STAT_TS  CHAR(14)  NOT NULL,
    MEMO_TX  CHAR(60)  NOT NULL DEFAULT '',
    PRIMARY KEY (ORD_NO, SEQ_NO)
);
