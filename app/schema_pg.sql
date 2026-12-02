-- PostgreSQL 16 版建表脚本（与 app/models.py 等价），用于在正式库上复现同一套约束。
-- 主键用原生 UUID 类型：不在主键上挂任何易变函数默认值（时不检查约束、也不拖慢写入）。
-- 使用方式：psql -f app/schema_pg.sql（库地址与口令由环境变量注入，不写进本文件）。

CREATE TABLE IF NOT EXISTS activities (
    id             UUID         PRIMARY KEY,
    title          VARCHAR(200) NOT NULL,
    capacity       INTEGER      NOT NULL,
    enrolled_count INTEGER      NOT NULL DEFAULT 0,
    waitlist_seq   INTEGER      NOT NULL DEFAULT 0,
    created_at     TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ  NOT NULL DEFAULT now(),
    deleted_at     TIMESTAMPTZ  NULL,
    CONSTRAINT ck_activities_capacity_non_negative CHECK (capacity >= 0),
    CONSTRAINT ck_activities_no_oversell CHECK (enrolled_count >= 0 AND enrolled_count <= capacity),
    CONSTRAINT ck_activities_waitlist_seq CHECK (waitlist_seq >= 0)
);

CREATE TABLE IF NOT EXISTS enrollments (
    id          UUID        PRIMARY KEY,
    activity_id UUID        NOT NULL REFERENCES activities(id) ON DELETE CASCADE,
    member_id   VARCHAR(64) NOT NULL,
    status      VARCHAR(16) NOT NULL,
    waitlist_no INTEGER     NULL,
    arrival_ms  INTEGER     NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_enrollments_activity_member UNIQUE (activity_id, member_id),
    CONSTRAINT uq_enrollments_waitlist_no     UNIQUE (activity_id, waitlist_no),
    CONSTRAINT ck_enrollments_status CHECK (status IN ('enrolled', 'waitlisted')),
    CONSTRAINT ck_enrollments_waitlist_no CHECK (
        (status = 'enrolled' AND waitlist_no IS NULL)
        OR (status = 'waitlisted' AND waitlist_no IS NOT NULL AND waitlist_no >= 1)
    )
);

CREATE INDEX IF NOT EXISTS ix_enrollments_activity_status ON enrollments (activity_id, status);

-- 活动 id 由应用层生成（UUID 字符串），这里只负责表结构与约束。
